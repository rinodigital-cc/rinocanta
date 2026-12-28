#!/usr/bin/env python3
"""RINO CANTA LAB — autocorreção da sincronia, sem revisão humana (20/12/2026).

Pedido do o titular do canal: "não quero ter que validar nada, quero que faça o teste várias vezes e aprove".
Roda no vigia depois da conferência e do ajuste fino (ajustar_sync). Para cada música do fluxo automático
cuja conferência REPROVOU por sincronização:
  1. junta o que o reconhecimento de fala ouviu (as duas escutas: sync_asr.json e sync_asr_b.json);
  2. reúne letras candidatas: todas as letras sincronizadas do LRCLIB que batem com a gravação
     (título, artista e duração ±3 s) e a letra atual com o deslocamento medido corrigido;
  3. testa cada candidata contra a voz, do mesmo jeito que a conferência (fala + início das linhas);
  4. se uma candidata passa e é diferente da atual, aplica pelo painel (corrigir_letra): o motor refaz a
     letra e o vídeo, o vigia reaplica o padrão e a conferência completa roda de novo; se aprovar, sobe PRIVADO;
  5. no máximo 3 trocas por música; cada letra testada fica registrada em <pasta>/auto_sync.json.
Se nenhuma candidata passar, a música fica parada com o motivo (a tela "Ao vivo" mostra) e nada sobe.

Uso: python auto_sync.py --lab <LAB> --ffmpeg <ffmpeg> [--musica "TKO"] [--simular]
"""
import argparse, glob, hashlib, json, os, re, sys, time, urllib.request, wave
from urllib.parse import urlencode

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import numpy as np  # noqa: E402
import conferir_lab as C  # noqa: E402
import validar_sync_asr as V  # noqa: E402
import rino_comum as R  # noqa: E402
import letras  # noqa: E402

MAX_TROCAS = 3
PAINEL = "http://127.0.0.1:8768/gestao/api/"


# ------------------------------------------------------------------ letras candidatas
def lrc_para_linhas(texto, duracao):
    """[(inicio, texto, [(palavra_norm, t)])] a partir de um LRC; palavras espalhadas pela duração da linha."""
    marcas = []
    for l in (texto or "").splitlines():
        m = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\](.*)", l)
        if m:
            marcas.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    marcas.sort()
    out = []
    for i, (t, txt) in enumerate(marcas):
        ws = [V.norm(p) for p in txt.split() if V.norm(p)]
        if not ws:
            continue
        fim = marcas[i + 1][0] if i + 1 < len(marcas) else min(duracao, t + 6)
        dur = max(0.4, min(fim - t, 0.45 * len(ws) + 0.6))
        out.append((t, txt, [(w, t + dur * k / len(ws)) for k, w in enumerate(ws)]))
    return out


def deslocar_lrc(texto, d):
    def f(m):
        t = max(0.0, int(m.group(1)) * 60 + float(m.group(2)) + d)
        return "[%02d:%05.2f]" % (int(t // 60), t - 60 * int(t // 60))
    return re.sub(r"\[(\d+):(\d+(?:\.\d+)?)\]", f, texto)


def _med(v):
    v = sorted(v)
    return None if not v else (v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2)


def pela_voz(lrc, duracao, palavras):
    """21/12: reposiciona cada linha onde a voz foi ouvida (uma escuta). O resultado é testado com a OUTRA
    escuta e com o início de voz (onset), nunca com a mesma escuta que o gerou."""
    linhas = lrc_para_linhas(lrc, duracao)
    if not linhas:
        return None
    a = V.avaliar(linhas, palavras)
    atraso = a.get("atraso_bruto_s")
    por = a.get("por_linha") or []
    if atraso is None or len(por) != len(linhas):
        return None
    offs = [None if p["erro"] is None else p["erro"] + atraso for p in por]
    medidos = [i for i, o in enumerate(offs) if o is not None]
    if len(medidos) < 0.5 * len(offs):
        return None
    sm = []
    for i in range(len(offs)):
        viz = [offs[j] for j in medidos if j != i and abs(j - i) <= 3]
        mv = _med(viz)
        if offs[i] is not None and (mv is None or abs(offs[i] - mv) <= 1.5):
            sm.append(offs[i])
        else:
            sm.append(mv)
    for i in range(len(sm)):          # linhas sem medida: interpola entre vizinhas medidas
        if sm[i] is None:
            ant = next((sm[j] for j in range(i - 1, -1, -1) if sm[j] is not None), None)
            pos = next((sm[j] for j in range(i + 1, len(sm)) if sm[j] is not None), None)
            sm[i] = ant if pos is None else pos if ant is None else (ant + pos) / 2
    out, ult = [], -1.0
    for (st, txt, _), o in zip(linhas, sm):
        t = max(0.0, st + (o or 0.0), ult + 0.3)
        ult = t
        out.append("[%02d:%05.2f] %s" % (int(t // 60), t - 60 * int(t // 60), txt))
    fim = min(duracao - 0.1, ult + 4.0)
    if fim > ult:
        out.append("[%02d:%05.2f] " % (int(fim // 60), fim - 60 * int(fim // 60)))
    return "\n".join(out) + "\n"


def letra_em_uso(pasta):
    """26/12: a letra que está NO VÍDEO é o letra.ass (o ajuste fino e reprocessos mexem nele); o letra.lrc pode
    ser antigo (Fullgás: lrc de 19/12 com linhas até 18 s fora do ass de 20/12). Todas as candidatas partem daqui."""
    ass = os.path.join(pasta, "letra.ass")
    lrc = os.path.join(pasta, "letra.lrc")
    if os.path.exists(ass):
        try:
            linhas = V.linhas_ass(ass)
            fim = 0.0
            for l in open(ass, encoding="utf-8"):
                if l.startswith("Dialogue:") and re.search(r"\\kf?\d", l):
                    fim = max(fim, V.t2s(l.split(",", 9)[2]))
            if linhas:
                out = ["[%02d:%05.2f] %s" % (int(st // 60), st - 60 * int(st // 60), txt) for st, txt, _ in linhas]
                if fim > linhas[-1][0]:
                    out.append("[%02d:%05.2f] " % (int(fim // 60), fim - 60 * int(fim // 60)))
                return "\n".join(out) + "\n"
        except Exception:
            pass
    return open(lrc, encoding="utf-8").read() if os.path.exists(lrc) else ""


def pelo_alinhador(lrc, duracao, alinhamento):
    """26/12: reposiciona cada linha onde o alinhador forçado (alinhador.py, MMS) encaixou a 1ª palavra na voz.
    É outro modelo, que não adivinha palavras: o resultado é julgado pelas DUAS escutas do Whisper e pelo onset."""
    linhas = lrc_para_linhas(lrc, duracao)
    al = (alinhamento or {}).get("linhas") or []
    if not linhas or not al:
        return None
    # casa as linhas pelo texto, em ordem (o alinhamento foi feito sobre o letra.ass desta mesma letra)
    offs, j = [], 0
    for st, txt, _ in linhas:
        alvo = V.norm(txt)[:24]
        k = j
        while k < len(al) and V.norm(al[k].get("linha", ""))[:24] != alvo:
            k += 1
        if k < len(al):
            d = al[k].get("diferenca")
            c = al[k].get("confianca") or 0
            offs.append(d if d is not None and c >= 0.02 else None)
            j = k + 1
        else:
            offs.append(None)
    medidos = [i for i, o in enumerate(offs) if o is not None]
    if len(medidos) < 0.6 * len(offs):
        return None
    return _reposicionar(linhas, offs, duracao)


def _reposicionar(linhas, offs, duracao):
    medidos = [i for i, o in enumerate(offs) if o is not None]
    sm = []
    for i in range(len(offs)):
        viz = [offs[j] for j in medidos if j != i and abs(j - i) <= 3]
        mv = _med(viz)
        if offs[i] is not None and (mv is None or abs(offs[i] - mv) <= 1.5):
            sm.append(offs[i])
        else:
            sm.append(mv)
    for i in range(len(sm)):
        if sm[i] is None:
            ant = next((sm[j] for j in range(i - 1, -1, -1) if sm[j] is not None), None)
            pos = next((sm[j] for j in range(i + 1, len(sm)) if sm[j] is not None), None)
            sm[i] = ant if pos is None else pos if ant is None else (ant + pos) / 2
    out, ult = [], -1.0
    for (st, txt, _), o in zip(linhas, sm):
        t = max(0.0, st + (o or 0.0), ult + 0.3)
        ult = t
        out.append("[%02d:%05.2f] %s" % (int(t // 60), t - 60 * int(t // 60), txt))
    fim = min(duracao - 0.1, ult + 4.0)
    if fim > ult:
        out.append("[%02d:%05.2f] " % (int(fim // 60), fim - 60 * int(fim // 60)))
    return "\n".join(out) + "\n"


def candidatos_lrclib(musica, artista, duracao, titulo_origem="", fetch=None):
    fetch = fetch or R._fetch_padrao
    achados, vistos = [], set()
    for m, a in R.candidatos(musica, artista, titulo_origem):
        try:
            res = fetch("https://lrclib.net/api/search?" + urlencode({"track_name": m, "artist_name": a}))
        except Exception:
            continue
        for r in (res if isinstance(res, list) else [res])[:40]:
            if not isinstance(r, dict) or r.get("id") in vistos:
                continue
            vistos.add(r.get("id"))
            if R.confere_registro(r, m, a, duracao, True) is None:
                achados.append({"origem": "LRCLIB %s" % r.get("id"), "id": r.get("id"), "lrc": r["syncedLyrics"]})
    return achados


# ------------------------------------------------------------------ medição
def onsets(pasta, ffmpeg):
    a = C.audio(ffmpeg, os.path.join(pasta, "original.mp3"))
    b = C.audio(ffmpeg, os.path.join(pasta, "instrumental.wav"))
    n = min(len(a), len(b)); a, b = a[:n], b[:n]
    g = float(np.dot(a[::7], b[::7]) / max(1e-9, np.dot(b[::7], b[::7])))
    voz = a - g * b
    nq = n // C.HOP
    env = np.sqrt(np.mean(voz[:nq * C.HOP].reshape(nq, C.HOP) ** 2, axis=1))
    sm = np.convolve(env, np.ones(3) / 3, mode="same")
    p50, p90 = np.percentile(sm, 50), np.percentile(sm, 90)
    acima = sm > p50 + 0.35 * (p90 - p50)
    abaixo15 = np.convolve(~acima, np.ones(15, dtype=int), mode="full")[:nq] == 15
    acima5 = np.convolve(acima, np.ones(5, dtype=int), mode="full")[4:4 + nq] == 5
    return np.where(np.concatenate([[False], abaixo15[:-1]]) & acima5)[0] / 100.0


def nota_onset(linhas, ons):
    erros = []
    for st, _, _ in linhas:
        c = ons[(ons >= st - 1.0) & (ons <= st + 1.0)]
        if len(c):
            erros.append(abs(float(c[np.argmin(np.abs(c - st))] - st)))
    if len(erros) < 0.5 * max(1, len(linhas)):
        return {"ok": False, "mediana_s": None, "dentro_0_3s": 0.0}
    med = float(np.median(erros)); ate03 = sum(1 for e in erros if e <= 0.3) / len(erros)
    return {"ok": med <= C.LIMITES["mediana"] and ate03 >= C.LIMITES["ate03"], "mediana_s": round(med, 2), "dentro_0_3s": round(ate03, 2)}


def escutas(pasta):
    out = []
    for n in ("sync_asr.json", "sync_asr_b.json"):
        try:
            j = json.load(open(os.path.join(pasta, n), encoding="utf-8"))
            if j.get("palavras"):
                out.append([tuple(w) for w in j["palavras"]])
        except Exception:
            pass
    return out


def testar(lrc, duracao, ouvidas, ons, linhas=None):
    # 3.1.25: a letra atual é medida com os tempos reais de cada palavra do letra.ass (o LRC só tem o início
    # da linha e as palavras ficam espalhadas por igual, o que confunde o teste em refrão repetido)
    linhas = linhas or lrc_para_linhas(lrc, duracao)
    melhor = None
    for pal in ouvidas:
        a = V.avaliar_com_bateria(linhas, pal)   # 3.1.24: só aprova se passar nos 20 testes de sabotagem
        if melhor is None or (a["status"] == "aprovada", a.get("dentro_1_0s") or 0, a["casadas"]) > \
                (melhor["status"] == "aprovada", melhor.get("dentro_1_0s") or 0, melhor["casadas"]):
            melhor = a
    o = nota_onset(linhas, ons) if ons is not None else {"ok": False}
    ok = bool(melhor) and melhor["status"] == "aprovada" and o.get("ok")
    pontos = (2 if ok else 0) + (melhor.get("dentro_1_0s") or 0 if melhor else 0) + (o.get("dentro_0_3s") or 0)
    return {"ok": ok, "pontos": round(pontos, 3), "fala": {k: (melhor or {}).get(k) for k in
            ("status", "casadas", "linhas", "dentro_1_0s", "atraso_whisper_s", "erros_grosseiros", "bateria")}, "inicio_das_linhas": o}


# ------------------------------------------------------------------ painel
def job_ok_para_auto(lab, pasta, job):
    if job in C.nao_retomar(lab) or os.path.basename(os.path.abspath(pasta)) in C.nao_retomar(lab):
        return False
    marca = os.path.join(lab, ".auto_desde")
    if not os.path.exists(marca):
        return False
    incluidas = C.auto_incluidas(lab)
    return job in incluidas or C.job_inicio(pasta, job) >= float(open(marca).read().strip() or 0)


def aplicar(job, lrc):
    corpo = {"job": job, "acao": "corrigir_letra", "params": {"lrc": lrc}}
    req = urllib.request.Request(PAINEL + "reprocessar", data=json.dumps(corpo).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


REGRAS = 8   # 8 = conferência v3.2c (2 linhas seguidas > 1,5 s reprovam; trechos até 1,0 s) (3.1.29); 7 = bateria só em linhas ouvidas + "outra linha ouvida" (3.1.27); 6 = letra atual medida com os tempos do letra.ass (3.1.25); 5 = conferência v3.2 sem palavras inventadas + 20 testes de sabotagem (3.1.24); 4 = candidatas partem do letra.ass (3.1.23); 2 = reposicionados pela voz (3.1.14); 3 = pelo alinhador forçado e deslocamentos das escutas novas (3.1.21)


def h(t):
    return hashlib.sha256(re.sub(r"\s+", " ", t or "").strip().encode()).hexdigest()[:16]


def corrigir(lab, pasta, ffmpeg, simular=False, fetch=None):
    titulo, artista = C.ficha(pasta)
    cj = os.path.join(pasta, "conferencia.json")
    conf = json.load(open(cj, encoding="utf-8"))
    estado_p = os.path.join(pasta, "auto_sync.json")
    est = json.load(open(estado_p, encoding="utf-8")) if os.path.exists(estado_p) else {"trocas": 0, "testadas": {}, "historico": []}
    if est.get("regras", 1) < REGRAS:   # regras novas: o limite de trocas recomeça
        est["trocas"] = 0
        # 3.1.27: o que a conferência antiga recusou pode passar na nova; volta a valer uma vez
        est["recusadas"] = []; est.pop("repetida", None)
    if est.get("trocas", 0) >= MAX_TROCAS:
        return "%s: já troquei a letra %d vezes; parada até uma fonte nova" % (titulo, est["trocas"])
    with wave.open(os.path.join(pasta, "instrumental.wav"), "rb") as w:
        duracao = w.getnframes() / w.getframerate()
    ouvidas = escutas(pasta)
    if not ouvidas:
        return "%s: sem escuta gravada ainda; espero a conferência" % titulo
    ons = onsets(pasta, ffmpeg)
    atual = letra_em_uso(pasta)
    meta = {}
    try:
        meta = json.load(open(os.path.join(pasta, "metadados_origem.json"), encoding="utf-8"))
    except Exception:
        pass
    cands = []
    if atual:
        cands.append({"origem": "letra atual", "lrc": atual})
        base = testar(atual, duracao, ouvidas, ons)
        d = base["fala"].get("atraso_whisper_s")
        if d and abs(d) >= 0.25:
            cands.append({"origem": "letra atual deslocada %+.2f s" % d, "lrc": deslocar_lrc(atual, d)})
    cands += candidatos_lrclib(titulo, artista, duracao, meta.get("title", ""), fetch)
    # 26/12: letra reposicionada pelo alinhador forçado (outro modelo); julgada pelas duas escutas + onset
    try:
        alj = json.load(open(os.path.join(pasta, "alinhamento.json"), encoding="utf-8"))
    except Exception:
        alj = None
    if atual and alj:
        v = pelo_alinhador(atual, duracao, alj)
        if v:
            cands.append({"origem": "letra atual reposicionada pelo alinhador", "lrc": v})
        difs = [l.get("diferenca") for l in alj.get("linhas") or [] if l.get("diferenca") is not None]
        dm = _med(difs)
        if dm is not None and abs(dm) >= 0.25:
            cands.append({"origem": "letra atual deslocada %+.2f s (alinhador)" % dm, "lrc": deslocar_lrc(atual, dm)})
    for ou in ouvidas:   # deslocamento medido por cada escuta (as escutas novas usam a voz separada)
        if atual:
            d2 = V.avaliar(lrc_para_linhas(atual, duracao), ou).get("atraso_bruto_s")
            if d2 is not None and abs(d2) >= 0.25 and not any(c["origem"].endswith("%+.2f s" % d2) for c in cands):
                cands.append({"origem": "letra atual deslocada %+.2f s" % d2, "lrc": deslocar_lrc(atual, d2)})
    # 21/12: reposicionar pela voz. Gerado com uma escuta, julgado só pela outra (+ onset).
    if len(ouvidas) >= 2:
        for base_c in [c for c in cands if not c["origem"].startswith("letra atual deslocada")][:3]:
            for k in range(2):
                v = pela_voz(base_c["lrc"], duracao, ouvidas[k])
                if v:
                    cands.append({"origem": "%s reposicionada pela voz (escuta %d)" % (base_c["origem"], k + 1),
                                  "lrc": v, "julgar": [ouvidas[1 - k]]})
    resultados = []
    for c in cands:
        try:
            lrc, _, _ = letras.convert(c["lrc"], duracao)
        except Exception as e:
            resultados.append({"origem": c["origem"], "erro": str(e)[:120]}); continue
        lin_ass = None
        if c["origem"] == "letra atual" and os.path.exists(os.path.join(pasta, "letra.ass")):
            try:
                lin_ass = V.linhas_ass(os.path.join(pasta, "letra.ass")) or None
            except Exception:
                lin_ass = None
        r = testar(lrc, duracao, c.get("julgar") or ouvidas, ons, lin_ass)
        r.update(origem=c["origem"], hash=h(lrc), lrc=lrc)
        resultados.append(r)
        est["testadas"][r["hash"]] = {k: r[k] for k in ("origem", "ok", "pontos", "fala", "inicio_das_linhas")}
    # letra que já foi aplicada (ou remedida) e mesmo assim reprovou na conferência completa não volta
    try:
        atual_hash = h(letras.convert(atual, duracao)[0]) if atual else ""
    except Exception:
        atual_hash = h(atual)
    recusadas = set(est.get("recusadas", []))
    if atual_hash and (atual_hash in est.get("aplicadas", []) or est.get("repetida") == atual_hash):
        recusadas.add(atual_hash)
    est["recusadas"] = sorted(recusadas)
    validos = [r for r in resultados if r.get("ok") and r["hash"] not in recusadas]
    validos.sort(key=lambda r: -r["pontos"])
    resumo = "; ".join("%s: %s (%.2f)" % (r["origem"], "passa" if r.get("ok") else "não passa", r.get("pontos", 0))
                       for r in resultados if "pontos" in r)
    est["ultima_analise"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    msg = ""
    if not validos:
        est["situacao"] = "nenhuma letra disponível bate com a voz desta gravação"
        msg = "%s: nenhuma letra nova passou no teste (%d testadas, %d já recusadas pela conferência completa): %s" % (
            titulo, len(resultados), len(recusadas), resumo)
    else:
        melhor = validos[0]
        if melhor["hash"] == atual_hash:
            est["repetida"] = atual_hash
            est["situacao"] = "letra atual passa no teste; a conferência completa roda de novo"
            if not simular:
                os.replace(cj, cj + ".antes-auto-" + time.strftime("%Y%m%d-%H%M%S"))   # força nova conferência
            msg = "%s: a letra atual passa quando medida de novo; conferência completa vai repetir" % titulo
        else:
            job = conf.get("job") or C.job_da_pasta(pasta)
            est["situacao"] = "letra trocada por %s; refazendo vídeo e conferência" % melhor["origem"]
            est["trocas"] = est.get("trocas", 0) + 1
            est.setdefault("aplicadas", []).append(melhor["hash"])
            est["historico"].append({"quando": est["ultima_analise"], "aplicada": melhor["origem"], "pontos": melhor["pontos"]})
            if not simular:
                open(os.path.join(pasta, "letra.lrc.antes-auto-" + time.strftime("%Y%m%d-%H%M%S")), "w", encoding="utf-8").write(atual)
                aplicar(job, melhor["lrc"])
            msg = "%s: letra trocada por %s (fala %s, início das linhas %s); vídeo sendo refeito" % (
                titulo, melhor["origem"], melhor["fala"].get("dentro_1_0s"), melhor["inicio_das_linhas"].get("dentro_0_3s"))
    est["resultado"] = msg
    if not simular:
        est["regras"] = REGRAS
        json.dump(est, open(estado_p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return msg


def precisa(pasta):
    cj = os.path.join(pasta, "conferencia.json")
    if not os.path.exists(cj) or not os.path.exists(os.path.join(pasta, "letra.ass")):
        return False
    c = json.load(open(cj, encoding="utf-8"))
    if c.get("ok") or (c.get("arquivos") or {}).get("problemas"):
        return False
    sync_ruim = not (c.get("sincronizacao") or {}).get("ok") or (c.get("sincronizacao_asr") or {}).get("status") == "reprovada"
    if not sync_ruim:
        return False
    est_p = os.path.join(pasta, "auto_sync.json")
    if os.path.exists(est_p):   # já analisada depois desta conferência: espera o resultado da troca
        try:
            regras = json.load(open(est_p, encoding="utf-8")).get("regras", 1)
        except Exception:
            regras = 1
        # 23/12: analisada com regras antigas (sem "pela voz") → analisa de novo uma vez
        if regras >= REGRAS and os.path.getmtime(est_p) >= os.path.getmtime(cj):
            return False
    return bool(c.get("ajuste_tentado"))   # o ajuste fino (ajustar_sync) vem primeiro


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--musica", default="")
    ap.add_argument("--simular", action="store_true")
    a = ap.parse_args()
    for pasta in sorted(glob.glob(os.path.join(a.lab, "dados_piloto", "faixas", "*"))):
        t = C.ficha(pasta)[0]
        if not t or (a.musica and a.musica.lower() not in t.lower()):
            continue
        if not a.musica and not precisa(pasta):
            continue
        job = C.job_da_pasta(pasta)
        if not a.musica and not job_ok_para_auto(a.lab, pasta, job):
            continue
        try:
            print(corrigir(a.lab, pasta, a.ffmpeg, a.simular), flush=True)
        except Exception as e:
            print("ERRO em %s: %r" % (t, e), flush=True)


if __name__ == "__main__":
    main()
