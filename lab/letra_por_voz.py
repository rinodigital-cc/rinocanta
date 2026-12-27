"""letra_por_voz.py — 3.1.26 (27/12/2026)

Para música cuja letra só existe com tempos de OUTRA versão (ex.: Sweet '69: letra do álbum, 3:45; vídeo
oficial 3:33, o motor falha na etapa letra porque a letra passa do fim do áudio).

O que faz, para cada pasta listada em letra_por_voz.txt (uma vez por letra.lrc):
  1. ouve a voz separada da gravação (Whisper, .venv-sync) e grava <pasta>/escuta_livre.json;
  2. casa o TEXTO da letra (a ordem das linhas, não os tempos) com as palavras ouvidas, em toda a música;
  3. cada linha ganha o tempo em que foi ouvida; linha não ouvida é interpolada entre vizinhas;
     linhas do fim que não cabem no áudio (versão mais curta) saem;
  4. se ≥ 60% das linhas foram ouvidas, aplica pelo painel (corrigir_letra). O motor refaz o vídeo e a
     conferência completa (2 escutas + 20 testes de sabotagem) decide se sobe. Nada sobe sem ela.

Uso: python letra_por_voz.py --lab <LAB> --ffmpeg <ffmpeg>
"""
import argparse, hashlib, json, os, re, subprocess, sys, time, wave

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import validar_sync_asr as V  # noqa: E402

VERSAO = "letra_por_voz v2 27/12/2026 (destrava letra.ass incompleto)"
MIN_OUVIDAS = 0.60


def listados(lab):
    p = os.path.join(lab, "letra_por_voz.txt")
    if not os.path.exists(p):
        return []
    return [l.split("#", 1)[0].strip() for l in open(p, encoding="utf-8") if l.split("#", 1)[0].strip()]


def ler_lrc(texto):
    marcas = []
    for l in (texto or "").splitlines():
        m = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\](.*)", l)
        if m:
            marcas.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    marcas.sort(key=lambda x: x[0])
    return [(t, x) for t, x in marcas if [w for w in x.split() if V.norm(w)]]


def fmt(t):
    return "[%02d:%05.2f]" % (int(t // 60), t - 60 * int(t // 60))


def posicionar(lrc, duracao, palavras):
    """Devolve (lrc_novo, info). palavras = [(inicio, fim, texto)] ouvidas na gravação."""
    linhas = ler_lrc(lrc)
    if not linhas:
        return None, {"erro": "letra vazia"}
    pal, _ = V.limpar_alucinacoes(palavras)
    A = [(V.norm(w), st) for st, _, w in pal if V.norm(w)]
    fim_lrc = max(t for t, _ in linhas) + 4.0
    esc = min(1.0, duracao / fim_lrc) if fim_lrc > 0 else 1.0   # versão mais curta: aproxima os tempos
    L, dono, rel = [], [], []
    for li, (t, x) in enumerate(linhas):
        ws = [V.norm(w) for w in x.split() if V.norm(w)]
        for k, w in enumerate(ws):
            L.append((w, t * esc + 0.35 * k)); dono.append(li); rel.append(0.35 * k)
    antes = V.LIMITES["desempate_s"]
    try:
        V.LIMITES["desempate_s"] = 0.01
        pares = V.alinhar(L, A, janela=45.0)
    finally:
        V.LIMITES["desempate_s"] = antes
    por = [[] for _ in linhas]
    for i, k in pares:
        por[dono[i]].append(A[k][1] - rel[i])
    n_ws = [len([w for w in x.split() if V.norm(w)]) for _, x in linhas]
    ini = [V.mediana(v) if len(v) >= max(2, -(-n_ws[li] * 4 // 10)) else None for li, v in enumerate(por)]
    # linha fora de ordem (casou com repetição errada) vira não ouvida
    for li in range(len(ini)):
        if ini[li] is None:
            continue
        prev = [ini[j] for j in range(li) if ini[j] is not None]
        if prev and ini[li] < prev[-1] + 0.3:
            ini[li] = None
    ouvidas = sum(1 for x in ini if x is not None)
    info = {"linhas": len(linhas), "ouvidas": ouvidas, "fracao": round(ouvidas / len(linhas), 2), "escala": round(esc, 3)}
    if ouvidas / len(linhas) < MIN_OUVIDAS:
        info["erro"] = "só %d de %d linhas ouvidas" % (ouvidas, len(linhas))
        return None, info
    orig = [t for t, _ in linhas]
    idx = [i for i, x in enumerate(ini) if x is not None]
    out = list(ini)
    for i in range(len(out)):
        if out[i] is not None:
            continue
        a = max([j for j in idx if j < i], default=None)
        b = min([j for j in idx if j > i], default=None)
        if a is not None and b is not None and orig[b] > orig[a]:
            out[i] = ini[a] + (ini[b] - ini[a]) * (orig[i] - orig[a]) / (orig[b] - orig[a])
        elif a is not None:
            out[i] = ini[a] + (orig[i] - orig[a]) * esc
        elif b is not None:
            out[i] = ini[b] - (orig[b] - orig[i]) * esc
    novas, ult, cortadas = [], -1.0, 0
    for (t, x), s in zip(linhas, out):
        s = max(s, ult + 0.3, 0.0)
        if s > duracao - 1.0:
            cortadas += 1
            continue
        novas.append((s, x)); ult = s
    if not novas:
        return None, dict(info, erro="nenhuma linha cabe no áudio")
    ultima_n = len(novas[-1][1].split())
    fim = min(duracao - 0.05, novas[-1][0] + max(2.0, 0.5 * ultima_n + 1.0))
    texto = "\n".join("%s %s" % (fmt(s), x) for s, x in novas) + "\n%s\n" % fmt(fim)
    info["cortadas_no_fim"] = cortadas
    return texto, info


def ouvir(pasta, ffmpeg, lab):
    """Roda dentro do .venv-sync (faster_whisper)."""
    from faster_whisper import WhisperModel
    import rino_comum
    lrc = open(os.path.join(pasta, "letra.lrc"), encoding="utf-8").read()
    lingua = rino_comum.idioma(" ".join(x for _, x in ler_lrc(lrc)))
    t0 = time.time()
    m = WhisperModel(V.achar_modelo(lab, ""), device="cpu", compute_type="int8",
                     cpu_threads=max(1, (os.cpu_count() or 2) - 1))
    segs, info = m.transcribe(V.voz(pasta, ffmpeg), language=lingua, word_timestamps=True, beam_size=5,
                              condition_on_previous_text=False, vad_filter=False)
    pal = [[round(w.start, 2), round(w.end, 2), w.word] for s in segs for w in (s.words or [])]
    json.dump({"versao": VERSAO, "palavras": pal, "idioma": getattr(info, "language", ""), "segundos": round(time.time() - t0)},
              open(os.path.join(pasta, "escuta_livre.json"), "w", encoding="utf-8"), ensure_ascii=False)


def retomar(job):
    import urllib.request
    req = urllib.request.Request("http://127.0.0.1:8768/gestao/api/revisao", data=json.dumps({"job": job}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")[:200]


def destravar(pasta, job, reg_item, retomar_fn=None):
    """27/12: o motor deixou um letra.ass PELA METADE quando falhou (Sweet '69: parou na linha que passava do
    fim do áudio) e depois recusa toda nova tentativa ("Preservado arquivo existente: letra.ass").
    Se o letra.ass é mais velho que a letra.lrc e o vídeo ainda não existe, ele é sobra da falha: vai para
    letra.ass.incompleta-<data> e a produção é retomada. Uma vez por letra."""
    ass, lrc = os.path.join(pasta, "letra.ass"), os.path.join(pasta, "letra.lrc")
    if not (os.path.exists(ass) and os.path.exists(lrc)) or os.path.exists(os.path.join(pasta, "video.mp4")):
        return None
    if os.path.getmtime(ass) >= os.path.getmtime(lrc):
        return None
    sig = hashlib.sha256(open(lrc, "rb").read()).hexdigest()[:16]
    if reg_item.get("destravado") == sig:
        return None
    os.replace(ass, ass + ".incompleta-" + time.strftime("%Y%m%d-%H%M%S"))
    reg_item["destravado"] = sig
    r = (retomar_fn or retomar)(job)
    return "letra.ass incompleto da falha anterior guardado à parte; produção retomada (%s)" % r[:80]


def processar(lab, ffmpeg, aplicar=None):
    import alinhador_lab as AL
    import conferir_lab as C
    import letras
    if aplicar is None:
        import auto_sync
        aplicar = auto_sync.aplicar
    reg_p = os.path.join(lab, ".letra_por_voz.json")
    try:
        reg = json.load(open(reg_p, encoding="utf-8"))
    except Exception:
        reg = {}
    msgs = []
    for item in listados(lab):
        pasta = AL.achar_pasta(lab, item)
        lrc_p = pasta and os.path.join(pasta, "letra.lrc")
        if not pasta or not os.path.exists(lrc_p):
            msgs.append("%s: pasta ou letra.lrc não encontrada" % item); continue
        lrc = open(lrc_p, encoding="utf-8").read()
        sig = hashlib.sha256(lrc.encode()).hexdigest()[:16]
        if reg.get(pasta, {}).get("gerada"):
            try:
                m = destravar(pasta, C.job_da_pasta(pasta), reg[pasta])
                if m:
                    msgs.append("%s: %s" % (item, m))
            except Exception as e:
                msgs.append("%s: erro ao destravar: %r" % (item, e))
            continue   # letra já posicionada uma vez; a conferência completa decide
        if reg.get(pasta, {}).get("sig") == sig:
            continue   # erro só repete se a letra mudar
        esc = os.path.join(pasta, "escuta_livre.json")
        if not os.path.exists(esc):
            py = os.path.join(lab, ".venv-sync", "bin", "python")
            s = subprocess.run([py, os.path.abspath(__file__), "--ouvir", "--pasta", pasta, "--ffmpeg", ffmpeg, "--lab", lab],
                               capture_output=True, text=True, timeout=3 * 3600)
            if not os.path.exists(esc):
                reg[pasta] = {"sig": sig, "erro": (s.stdout + s.stderr)[-800:]}
                msgs.append("%s: erro ao ouvir: %s" % (item, (s.stdout + s.stderr)[-300:])); continue
        with wave.open(os.path.join(pasta, "instrumental.wav"), "rb") as w:
            duracao = w.getnframes() / w.getframerate()
        pal = [tuple(p) for p in json.load(open(esc, encoding="utf-8"))["palavras"]]
        novo, info = posicionar(lrc, duracao, pal)
        if not novo:
            reg[pasta] = {"sig": sig, "info": info}
            msgs.append("%s: não deu para posicionar (%s)" % (item, info.get("erro"))); continue
        novo, _, _ = letras.convert(novo, duracao)
        job = C.job_da_pasta(pasta)
        open(lrc_p + ".antes-por-voz-" + time.strftime("%Y%m%d-%H%M%S"), "w", encoding="utf-8").write(lrc)
        aplicar(job, novo)
        reg[pasta] = {"sig": sig, "gerada": hashlib.sha256(novo.encode()).hexdigest()[:16], "info": info,
                      "quando": time.strftime("%Y-%m-%dT%H:%M:%S")}
        msgs.append("%s: letra posicionada pela voz (%d de %d linhas ouvidas, %d cortadas no fim); vídeo sendo refeito" % (
            item, info["ouvidas"], info["linhas"], info.get("cortadas_no_fim", 0)))
    json.dump(reg, open(reg_p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return msgs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--ouvir", action="store_true")
    ap.add_argument("--pasta", default="")
    a = ap.parse_args()
    if a.ouvir:
        ouvir(a.pasta, a.ffmpeg, os.path.abspath(a.lab)); return
    for m in processar(os.path.abspath(a.lab), a.ffmpeg):
        print("[letra_por_voz] " + m, flush=True)


if __name__ == "__main__":
    main()
