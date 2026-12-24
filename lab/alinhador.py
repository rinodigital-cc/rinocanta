#!/usr/bin/env python3
"""RINO CANTA LAB — alinhamento forçado da letra na voz (23/12/2026). Roda no .venv-alinhar.

Por que: o reconhecimento de fala (Whisper) adivinha o que foi cantado e erra o tempo das palavras em até
1 s; em refrões repetidos ("T.K.O", "Killing in the name") ele casa a repetição errada. O alinhamento
forçado não adivinha: recebe a letra conhecida e encaixa cada letra de cada palavra na voz isolada, em
ordem, com o modelo multilíngue MMS (torchaudio.pipelines.MMS_FA, gratuito, roda no Mac, sem internet
depois de baixado). Trechos cantados que não estão na letra caem num coringa ("*") em vez de puxar a
letra para o lugar errado.

Saída: <pasta>/alinhamento.json
  palavras: [[inicio, fim, palavra, confianca], ...]   (na ordem da letra)
  linhas:   [{"inicio_letra", "inicio_voz", "diferenca", "confianca", "linha"}]
  resumo:   mediana |diferença|, fração de linhas a até 0,3 s / 1,0 s, confiança média
Uso: python alinhador.py --pasta <pasta> --ffmpeg <ffmpeg> [--ass letra.ass]
"""
import argparse, json, os, re, subprocess, sys, time, unicodedata

SR = 16000
TRECHO_S, MARGEM_S = 15.0, 2.0
VERSAO = "alinhador v2 MMS_FA 24/12/2026 (voz separada)"


def t2s(s):
    h, m, r = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(r)


def norm(p):
    """Palavra no alfabeto do modelo (a-z e apóstrofo); acentos viram a letra base."""
    p = unicodedata.normalize("NFKD", str(p).lower())
    p = "".join(c for c in p if not unicodedata.combining(c))
    return re.sub(r"[^a-z']", "", p).strip("'")


def linhas_ass(caminho):
    """[(inicio, texto, [palavra, ...])] das linhas cantadas do letra.ass (mesma leitura da conferência)."""
    vistos, out = set(), []
    for l in open(caminho, encoding="utf-8"):
        if not l.startswith("Dialogue:"):
            continue
        c = l.rstrip("\r\n").split(",", 9)
        if len(c) < 10 or not re.search(r"\\kf?\d", c[9]):
            continue
        ini = t2s(c[1])
        if round(ini, 2) in vistos:
            continue
        t, ws, t_primeira = ini, [], None
        for tags, palavra in re.findall(r"\{([^}]*)\}([^{]*)", c[9]):
            m = re.search(r"\\(k|kf|ko)(\d+)", tags)
            for p in palavra.replace("\\N", " ").split():
                if norm(p):
                    ws.append(norm(p))
                    if t_primeira is None:
                        t_primeira = t
            if m:
                t += int(m.group(2)) / 100.0
        texto = re.sub(r"\{[^}]*\}", "", c[9]).replace("\\N", " ").strip()
        if not ws:
            continue
        vistos.add(round(ini, 2))
        out.append((t_primeira, texto, ws))
    return sorted(out, key=lambda x: x[0])


def audio(ffmpeg, caminho):
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", caminho, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def voz(pasta, ffmpeg):
    """Voz isolada = original − instrumental (mesma conta da conferência)."""
    import numpy as np
    a = audio(ffmpeg, os.path.join(pasta, "original.mp3"))
    b = audio(ffmpeg, os.path.join(pasta, "instrumental.wav"))
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    g = float(np.dot(a[::7], b[::7]) / max(1e-9, np.dot(b[::7], b[::7])))
    v = (a - g * b).astype(np.float32)
    return v / (float(np.max(np.abs(v))) or 1.0) * 0.9


def voz_separada(pasta):
    """24/12: a voz que o próprio motor separou (voice.npy, 44,1 kHz, 2 canais) é muito mais limpa que
    original − instrumental (que deixa resto de bateria e guitarra). Devolve mono 16 kHz ou None."""
    p = os.path.join(pasta, "voice.npy")
    if not os.path.exists(p):
        return None
    import numpy as np, torch, torchaudio.functional as F
    v = np.load(p, mmap_mode="r")
    if v.ndim == 2:
        v = v.mean(axis=0 if v.shape[0] <= 2 else 1)
    t = F.resample(torch.from_numpy(np.ascontiguousarray(v, dtype=np.float32)), 44100, SR)
    t = t / (t.abs().max() or 1.0) * 0.9
    return t.numpy()


def emissoes(modelo, onda):
    """Probabilidades por quadro (~20 ms) em trechos de 15 s com 2 s de margem de cada lado
    (a música inteira de uma vez não cabe na memória)."""
    import torch
    n = onda.shape[-1]
    passo, margem = int(TRECHO_S * SR), int(MARGEM_S * SR)
    partes, ini = [], 0
    with torch.inference_mode():
        while ini < n:
            a, b = max(0, ini - margem), min(n, ini + passo + margem)
            e, _ = modelo(onda[:, a:b])
            e = torch.log_softmax(e, dim=-1)[0]
            q = e.shape[0] / (b - a)               # quadros por amostra neste trecho
            i0 = int(round((ini - a) * q))
            i1 = int(round((min(n, ini + passo) - a) * q))
            partes.append(e[i0:i1])
            ini += passo
    return torch.cat(partes, 0)


def alinhar_tokens(emissao, alvo):
    """Alinhamento CTC (Viterbi) de `alvo` (ids) na emissão; devolve [(inicio_q, fim_q, confianca)] por id."""
    import torch
    import torchaudio.functional as F
    ali, sc = F.forced_align(emissao.unsqueeze(0), torch.tensor([alvo], dtype=torch.int32), blank=0)
    spans = F.merge_tokens(ali[0], sc[0].exp())
    if len(spans) != len(alvo):
        raise RuntimeError("alinhamento devolveu %d trechos para %d símbolos" % (len(spans), len(alvo)))
    return [(s.start, s.end, float(s.score)) for s in spans]


def alinhar(linhas, onda, modelo, dicionario):
    import torch
    estrela = dicionario.get("*")
    alvo, mapa = [], []          # mapa: para cada id do alvo, (linha, palavra) ou None (coringa)
    for li, (_, _, ws) in enumerate(linhas):
        if estrela is not None:
            alvo.append(estrela); mapa.append(None)
        for wi, w in enumerate(ws):
            for ch in w:
                if ch in dicionario:
                    alvo.append(dicionario[ch]); mapa.append((li, wi))
    if estrela is not None:
        alvo.append(estrela); mapa.append(None)
    em = emissoes(modelo, torch.from_numpy(onda).unsqueeze(0))
    seg_por_q = onda.shape[0] / SR / em.shape[0]
    spans = alinhar_tokens(em, alvo)
    pal = {}
    for (q0, q1, c), m in zip(spans, mapa):
        if m is None:
            continue
        p = pal.setdefault(m, [q0, q1, []])
        p[0], p[1] = min(p[0], q0), max(p[1], q1)
        p[2].append(c)
    out = []
    for (li, wi), (q0, q1, cs) in sorted(pal.items()):
        out.append((li, wi, round(q0 * seg_por_q, 3), round(q1 * seg_por_q, 3), round(sum(cs) / len(cs), 3)))
    return out, round(seg_por_q, 5)


def resumir(linhas, palavras):
    por_linha = {}
    for li, wi, a, b, c in palavras:
        por_linha.setdefault(li, []).append((wi, a, b, c))
    res = []
    for li, (ini, txt, ws) in enumerate(linhas):
        p = sorted(por_linha.get(li, []))
        if not p:
            res.append({"inicio_letra": round(ini, 2), "inicio_voz": None, "diferenca": None, "confianca": None, "linha": txt[:60]})
            continue
        conf = round(sum(x[3] for x in p) / len(p), 3)
        res.append({"inicio_letra": round(ini, 2), "inicio_voz": p[0][1], "diferenca": round(p[0][1] - ini, 2),
                    "confianca": conf, "linha": txt[:60]})
    dif = sorted(abs(r["diferenca"]) for r in res if r["diferenca"] is not None)
    med = dif[len(dif) // 2] if dif else None
    resumo = {"linhas": len(res), "mediana_s": med,
              "ate_0_3s": round(sum(1 for d in dif if d <= 0.3) / max(1, len(dif)), 2),
              "ate_1_0s": round(sum(1 for d in dif if d <= 1.0) / max(1, len(dif)), 2),
              "confianca_media": round(sum(r["confianca"] or 0 for r in res) / max(1, len(res)), 3)}
    return res, resumo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", required=True)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--ass", default="letra.ass")
    a = ap.parse_args()
    import torch, torchaudio
    t0 = time.time()
    torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
    linhas = linhas_ass(os.path.join(a.pasta, a.ass))
    bundle = torchaudio.pipelines.MMS_FA
    modelo = bundle.get_model(with_star=True)
    dic = bundle.get_dict(star="*")
    onda = voz_separada(a.pasta)
    fonte = "voice.npy"
    if onda is None:
        onda, fonte = voz(a.pasta, a.ffmpeg), "original - instrumental"
    palavras, spq = alinhar(linhas, onda, modelo, dic)
    res, resumo = resumir(linhas, palavras)
    out = {"versao": VERSAO, "ass": a.ass, "voz": fonte, "segundos": round(time.time() - t0, 1), "seg_por_quadro": spq,
           "resumo": resumo, "linhas": res,
           "palavras": [[x[2], x[3], linhas[x[0]][2][x[1]], x[4]] for x in palavras],
           "feito_em": time.strftime("%Y-%m-%dT%H:%M:%S")}
    json.dump(out, open(os.path.join(a.pasta, "alinhamento.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("%s [%s]: %d linhas, mediana %.2f s, %d%% a até 0,3 s, %d%% a até 1 s, confiança %.2f (%.0f s)" % (
        os.path.basename(a.pasta), fonte, resumo["linhas"], resumo["mediana_s"] or -1, resumo["ate_0_3s"] * 100,
        resumo["ate_1_0s"] * 100, resumo["confianca_media"], out["segundos"]))


if __name__ == "__main__":
    main()
