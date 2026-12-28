#!/usr/bin/env python3
"""RINO CANTA LAB — 2ª validação de sincronização (reconhecimento de fala), v3 (20/12/2026).

v3 (bateria de erros de propósito nos dados reais do Mac, 19/12): a v2 deixava passar linhas trocadas de
lugar (a linha errada some do alinhamento e era só ignorada) e aprovava músicas com poucas linhas ouvidas.
Mudanças: âncora exige 40% das palavras da linha + uma palavra longa; linha sem âncora é procurada na música
inteira e, se foi ouvida longe num ponto que nenhuma outra linha explica, conta como erro; qualquer linha
mais de 3 s fora reprova; cobertura mínima 60% (abaixo disso: inconclusiva = conferir no ouvido).
Resultado nos dados reais: 0 aprovações erradas em letras corretas, erros pegos em 3 músicas bem ouvidas,
Shitlist (44% das linhas ouvidas) passa a pedir conferência no ouvido. Comando: --bateria.

v2 estável (19/12/2026):

Por que mudou: a v1 ficou "inconclusiva" em 100% das músicas (Shitlist 1 de 18 linhas, The Hunger 1 de 13),
então nenhuma música podia subir sozinha. Causas medidas nos dados gravados no Mac:
  1. casamento rígido: exigia um PAR de palavras seguidas idêntico entre as 4 primeiras da linha, numa
     janela de ±3 s; o Whisper erra/funde palavras e quase nada casava;
  2. idioma chutado: Que Beleza (português) foi transcrita como inglês.
A v2:
  - informa ao Whisper o idioma da própria letra (rino_comum.idioma);
  - ALINHA a sequência inteira de palavras da letra com a sequência ouvida (programação dinâmica, com
    tolerância a grafia e limite de ±6 s), como um alinhamento de texto — refrões repetidos não se confundem
    porque a ordem é respeitada;
  - erro de cada linha = mediana (tempo ouvido − tempo da palavra no vídeo) das palavras casadas;
  - desconta o atraso próprio do relógio do Whisper (mediana geral, aceito até ±1,0 s).
Calibração com os dados reais do Mac (palavras já ouvidas, reavaliadas): Love Letter 92% das linhas a até
1,0 s, Shitlist 91%, Cannibal 84% (aprovadas por você); Julia 35% e The Hunger 20% (as duas com problema de
sync conhecido) -> reprovadas/inconclusivas. Ou seja, separa o certo do errado.
Resultado (sync_asr.json):
  aprovada     -> ≥ 40% das linhas com âncora, |atraso do Whisper| ≤ 1,0 s, ≥ 80% das linhas a até 1,0 s
                  e nenhuma sequência de 3 linhas seguidas fora
  reprovada    -> âncoras suficientes, mas fora desses limites (letra fora do lugar)
  inconclusiva -> menos de 40% das linhas com âncora (voz muito mixada, modelo ausente)
Uso (Python do .venv-sync):
  python validar_sync_asr.py --pasta <pasta> --ffmpeg <ffmpeg> [--modelo <pasta|nome>] [--reavaliar]
"""
import argparse, glob, json, os, re, subprocess, sys, time, unicodedata

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import rino_comum  # noqa: E402

SR = 16000
LIMITES = {"cobertura_min": 0.60, "atraso_whisper_max": 1.0, "ate10": 0.80, "max_seguidas_fora": 2,
           "janela_s": 6.0, "semelhanca": 0.8, "erro_grosso_s": 3.0, "busca_margem": 2, "busca_frac": 0.7,
           "desempate_s": 0.05, "trechos_max_s": 1.0}
VERSAO = "v3.2c"


def t2s(s):
    h, m, r = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(r)


def norm(p):
    p = unicodedata.normalize("NFKD", str(p).lower())
    p = "".join(c for c in p if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", p)


def linhas_ass(caminho):
    """[(inicio_efetivo, texto, [(palavra_normalizada, tempo_no_video), ...])] das linhas cantadas."""
    vistos, out = set(), []
    for l in open(caminho, encoding="utf-8"):
        if not l.startswith("Dialogue:"):
            continue
        c = l.rstrip("\r\n").split(",", 9)
        if len(c) < 10:
            continue
        txt = c[9]
        if not re.search(r"\\kf?\d", txt):
            continue
        ini = t2s(c[1])
        if round(ini, 2) in vistos:
            continue
        t, ws = ini, []
        for tags, palavra in re.findall(r"\{([^}]*)\}([^{]*)", txt):
            m = re.search(r"\\(k|kf|ko)(\d+)", tags)
            for p in palavra.replace("\\N", " ").split():
                if norm(p):
                    ws.append((norm(p), t))
            if m:
                t += int(m.group(2)) / 100.0
        texto = re.sub(r"\{[^}]*\}", "", txt).replace("\\N", " ").strip()
        if not ws or len(texto) < 2:
            continue
        vistos.add(round(ini, 2))
        out.append((ws[0][1], texto, ws))
    return sorted(out, key=lambda x: x[0])


def semelhanca(a, b):
    if a == b:
        return 1.0
    if len(a) < 3 or len(b) < 3:
        return 0.0
    i = 0
    while i < len(a) and i < len(b) and a[i] == b[i]:
        i += 1
    if i >= 3:   # mesmo radical: "gonna"/"gon", "beleza"/"belezas"
        return 2.0 * i / (len(a) + len(b))
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def alinhar(L, A, janela=None, minimo=None):
    """Alinhamento global (maior soma de semelhanças preservando a ordem) entre palavras da letra L=[(w,t)]
    e palavras ouvidas A=[(w,t)]. Só casa palavras a até `janela` segundos. Devolve [(i, k)]."""
    janela = LIMITES["janela_s"] if janela is None else janela
    minimo = LIMITES["semelhanca"] if minimo is None else minimo
    n, m = len(L), len(A)
    S = [[0.0] * (m + 1) for _ in range(n + 1)]
    B = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        wi, ti = L[i - 1]
        Si, Sp, Bi = S[i], S[i - 1], B[i]
        for k in range(1, m + 1):
            best, b = Sp[k], 1
            if Si[k - 1] > best:
                best, b = Si[k - 1], 2
            wk, tk = A[k - 1]
            if abs(tk - ti) <= janela:
                s = semelhanca(wi, wk)
                # v3.2: desempate pelo tempo. Em refrão repetido (mesmas palavras a cada 2–3 s) o casamento
                # deslocado de uma repetição valia o mesmo; agora vale um pouco menos que o mais próximo.
                if s >= minimo and Sp[k - 1] + s - LIMITES["desempate_s"] * abs(tk - ti) > best:
                    best, b = Sp[k - 1] + s - LIMITES["desempate_s"] * abs(tk - ti), 3
            Si[k], Bi[k] = best, b
    pares, i, k = [], n, m
    while i > 0 and k > 0:
        if B[i][k] == 3:
            pares.append((i - 1, k - 1)); i -= 1; k -= 1
        elif B[i][k] == 1:
            i -= 1
        else:
            k -= 1
    return pares[::-1]


def mediana(v):
    v = sorted(v)
    n = len(v)
    return None if not n else (v[n // 2] if n % 2 else 0.5 * (v[n // 2 - 1] + v[n // 2]))


def _ancorada(L, dono, pares, li, v, nw):
    """v3: a linha só conta como medida com ≥ 40% das palavras casadas e ao menos uma palavra longa
    (palavras curtas idênticas, como "I" e "up", ancoravam linhas na hora errada)."""
    longas = [L[i][0] for i, k in pares if dono[i] == li and len(L[i][0]) >= 4]
    return bool(longas) and len(v) >= max(1, -(-int(nw * 4) // 10))


def _gemea(linhas, li, ws, t_ouvido):
    """Outra linha da letra, com o mesmo texto, mostrada perto de onde a frase foi ouvida (refrão repetido)."""
    conj = {w for w, _ in ws}
    for oj, o in enumerate(linhas):
        if oj == li or abs(o[0] - t_ouvido) > LIMITES["janela_s"]:
            continue
        if sum(1 for w, _ in o[2] if w in conj) >= -(-min(len(o[2]), len(ws)) * 6 // 10):
            return True
    return False


def _busca_livre(linhas, li, A):
    """v3: linha sem âncora perto de onde aparece. Procura a frase em toda a música; se ela foi ouvida
    longe, num ponto que nenhuma outra linha da letra explica, devolve o deslocamento (erro grosseiro)."""
    ws = linhas[li][2]
    if len(ws) < 3:
        return None
    t0, perto, melhor = ws[0][1], 0, (0, None)
    minimo = -(-int(len(ws) * LIMITES["busca_frac"] * 10) // 10)
    for k in range(len(A)):
        if semelhanca(ws[0][0], A[k][0]) < 0.8 and semelhanca(ws[1][0], A[k][0]) < 0.8:
            continue
        c, j, difs = 0, k, []
        limite_t = A[k][1] + (ws[-1][1] - t0) + 3.0   # v3.2: a frase ouvida tem de caber no tempo da linha
        for w, tw in ws:
            for q in range(j, min(len(A), j + 4)):
                if A[q][1] > limite_t:
                    break
                if semelhanca(w, A[q][0]) >= 0.8:
                    c += 1; j = q + 1; difs.append(A[q][1] - tw)
                    break
        off = mediana(difs) if difs else A[k][1] - t0
        if abs(off) <= LIMITES["janela_s"]:
            perto = max(perto, c)
        elif c >= minimo and c > melhor[0] and not _gemea(linhas, li, ws, A[k][1]):
            melhor = (c, off)
    if melhor[1] is not None and perto <= melhor[0] - LIMITES["busca_margem"]:
        return melhor[1]
    return None


def _outra_linha_ouvida(linhas, li, A):
    """v3.2b: onde a linha li aparece no vídeo, ouviu-se OUTRA linha da letra (≥ 60% das palavras dela) e quase
    nada da li (< 20%), e nenhuma linha com aquele texto aparece a até 1,5 s dali: linha no lugar errado.
    Devolve o deslocamento (tempo onde a outra linha aparece − tempo da li) ou None."""
    t0, txt, ws = linhas[li]
    t1 = linhas[li + 1][0] if li + 1 < len(linhas) else t0 + 0.5 * len(ws) + 1.0
    t1 = min(t1, t0 + 0.6 * len(ws) + 1.5)
    ouv = [w for w, t in A if t0 - 0.3 <= t < t1]
    if len(ouv) < 4 or len(ws) < 3:
        return None
    proprias = {w for w, _ in ws}
    if sum(1 for w in ouv if w in proprias) >= 0.2 * len(ouv):
        return None
    conj = set(ouv)
    melhor = None
    for oj, (to, _, wo) in enumerate(linhas):
        if oj == li or len(wo) < 3:
            continue
        if sum(1 for w, _ in wo if w in conj) >= 0.6 * len(wo):
            if melhor is None or abs(to - t0) < abs(melhor):
                melhor = to - t0
    if melhor is None or abs(melhor) <= 1.5:
        return None
    return -melhor


def limpar_alucinacoes(palavras):
    """v3.2: tira o que o Whisper inventa em trecho gritado/instrumental: rajada de 4+ palavras com o mesmo
    tempo de início (ex.: Killing, 150 palavras em 284,70 s) e a mesma palavra repetida 3+ vezes seguidas
    (ex.: "CURRENCY" 14 vezes). Devolve (palavras_limpas, quantas_saíram)."""
    p = list(palavras)
    fora = [False] * len(p)
    i = 0
    while i < len(p):
        j = i
        while j + 1 < len(p) and round(p[j + 1][0], 2) == round(p[i][0], 2):
            j += 1
        if j - i + 1 >= 4:
            for q in range(i, j + 1):
                fora[q] = True
        i = j + 1
    i = 0
    while i < len(p):
        j = i
        w = norm(p[i][2])
        while j + 1 < len(p) and w and norm(p[j + 1][2]) == w:
            j += 1
        if w and j - i + 1 >= 3:
            for q in range(i, j + 1):
                fora[q] = True
        i = j + 1
    return [x for x, f in zip(p, fora) if not f], sum(fora)


def avaliar(linhas, palavras):
    """palavras = [(inicio, fim, texto)] do Whisper."""
    palavras, inventadas = limpar_alucinacoes(palavras)
    L, dono = [], []
    for li, (_, _, ws) in enumerate(linhas):
        for w in ws:
            L.append(w); dono.append(li)
    A = [(norm(w), st) for st, _, w in palavras if norm(w)]
    pares = alinhar(L, A)
    por = [[] for _ in linhas]
    for i, k in pares:
        por[dono[i]].append(A[k][1] - L[i][1])
    erros = [mediana(v) if _ancorada(L, dono, pares, li, v, len(linhas[li][2])) else None for li, v in enumerate(por)]
    # prova forte = 60% das palavras da linha casadas, ou frase achada inteira pela busca livre.
    # Só linha com prova forte pode reprovar sozinha por erro grosseiro (evita alarme falso do alinhamento).
    forte = [e is not None and len(v) >= 0.6 * len(linhas[li][2]) for li, (e, v) in enumerate(zip(erros, por))]
    livres = 0
    for li in range(len(linhas)):
        if erros[li] is None:
            e = _busca_livre(linhas, li, A)
            if e is not None:
                erros[li] = e; forte[li] = True; livres += 1
    trocadas = 0
    for li in range(len(linhas)):
        if erros[li] is None:
            e = _outra_linha_ouvida(linhas, li, A)
            if e is not None:
                erros[li] = e; forte[li] = True; trocadas += 1
    medidos = [e for e in erros if e is not None]
    out = {"versao": VERSAO, "outra_linha_ouvida": trocadas, "linhas": len(linhas), "casadas": len(medidos), "palavras_casadas": len(pares),
           "achadas_longe": livres, "inventadas_ignoradas": inventadas, "fracao_casada": round(len(medidos) / max(1, len(linhas)), 2), "limites": LIMITES}
    atraso = mediana(medidos)
    out["atraso_bruto_s"] = None if atraso is None else round(atraso, 2)
    rel = [None if e is None or atraso is None else e - atraso for e in erros]
    out["por_linha"] = [{"inicio": round(st, 2), "erro": None if r is None else round(r, 2), "linha": txt[:60]}
                        for (st, txt, _), r in zip(linhas, rel)]
    if not linhas or out["fracao_casada"] < LIMITES["cobertura_min"]:
        # mesmo com pouca coisa ouvida, registra se o pouco que foi ouvido contradiz a letra (prova forte > 3 s)
        out["erros_grosseiros"] = sum(1 for r, f in zip(rel, forte) if f and r is not None and abs(r) > LIMITES["erro_grosso_s"])
        out["status"] = "inconclusiva"
        out["motivo"] = "o reconhecimento de fala só confirmou %d de %d linhas (mínimo %d%%): conferir no ouvido" % (
            len(medidos), len(linhas), int(LIMITES["cobertura_min"] * 100))
        return out
    out["atraso_whisper_s"] = round(atraso, 2)
    out["desvio_medio_s"] = round(mediana([abs(r) for r in rel if r is not None]), 2)
    out["dentro_1_0s"] = round(sum(1 for r in rel if r is not None and abs(r) <= 1.0) / len(medidos), 2)
    seguidas = maior = 0
    for r in rel:
        if r is None:
            continue
        seguidas = seguidas + 1 if abs(r) > 1.0 else 0
        maior = max(maior, seguidas)
    out["max_seguidas_fora"] = maior
    # v3.2c: duas linhas seguidas a mais de 1,5 s já são erro visível (TKO: 3 linhas +1,5 s davam 2 fora + 1 a 0,96 s)
    dupla = seg2 = 0
    for r in rel:
        if r is None:
            continue
        seg2 = seg2 + 1 if abs(r) > 1.5 else 0
        dupla = max(dupla, seg2)
    out["seguidas_acima_1_5s"] = dupla
    # v3.2: trecho inteiro deslocado. Se metade da letra estiver 1,2 s atrasada, a mediana fica no meio e cada
    # linha parece estar a só 0,6 s: passava. Agora compara blocos seguidos de linhas medidas entre si.
    med = [r for r in rel if r is not None]
    tam = max(4, len(med) // 4)
    blocos = [mediana(med[i:i + tam]) for i in range(0, len(med) - tam + 1, max(1, tam // 2))]
    out["diferenca_entre_trechos_s"] = round(max(blocos) - min(blocos), 2) if blocos else 0.0
    out["erros_grosseiros"] = sum(1 for r, f in zip(rel, forte) if f and r is not None and abs(r) > LIMITES["erro_grosso_s"])
    ok = (out["erros_grosseiros"] == 0 and abs(atraso) <= LIMITES["atraso_whisper_max"]
          and out["dentro_1_0s"] >= LIMITES["ate10"] and maior <= LIMITES["max_seguidas_fora"]
          and out["diferenca_entre_trechos_s"] <= LIMITES["trechos_max_s"] and dupla < 2)
    out["status"] = "aprovada" if ok else "reprovada"
    out["fora"] = ["%d:%04.1f (%+.2f s) %s" % (*divmod(p["inicio"], 60), p["erro"], p["linha"])
                   for p in out["por_linha"] if p["erro"] is not None and abs(p["erro"]) > 1.0][:8]
    if out["diferenca_entre_trechos_s"] > LIMITES["trechos_max_s"]:
        out["fora"].insert(0, "um trecho da letra está %.2f s fora em relação a outro" % out["diferenca_entre_trechos_s"])
    if abs(atraso) > LIMITES["atraso_whisper_max"]:
        out["fora"].insert(0, "letra inteira deslocada %+.2f s" % atraso)
    return out


# ------------------------------------------------------------------ bateria de erros de propósito
TIPOS_TESTE = ["original", "jitter_0.3s", "tudo_+0.5s", "tudo_+1.5s", "tudo_-1.5s", "tudo_+3s", "deriva_0a2s",
               "3_linhas_+1.5s", "metade_final_+1.2s", "trecho_trocado", "refrao_adiantado_2s"]
DEVE_APROVAR = {"original", "jitter_0.3s", "tudo_+0.5s"}


def _bloco_medido(medidas, alvo, k, n):
    """v3.2b: primeiro bloco de k linhas seguidas, a partir de `alvo`, que o reconhecimento mediu.
    Estragar linha que ninguém ouviu não prova nada (Killing: trecho 2:00–2:20 sem nenhuma palavra ouvida)."""
    if not medidas:
        return alvo
    for i0 in list(range(alvo, n - k + 1)) + list(range(alvo - 1, -1, -1)):
        if all(j in medidas for j in range(i0, i0 + k)):
            return i0
    return alvo


def mutar(linhas, tipo, semente=11, medidas=None):
    """Copia as linhas e estraga a sincronia de um jeito conhecido (para provar que o validador pega)."""
    r = [[t, x, [[w, tw] for w, tw in ws]] for t, x, ws in linhas]
    n, mid, x = len(r), len(r) // 2, [semente]

    def rnd():
        x[0] = (x[0] * 1103515245 + 12345) % 2147483648
        return x[0] / 2147483648

    def mover(i, d):
        r[i][0] += d
        for w in r[i][2]:
            w[1] += d
    if tipo == "jitter_0.3s":
        for i in range(n): mover(i, (rnd() - 0.5) * 0.6)
    elif tipo.startswith("tudo_"):
        for i in range(n): mover(i, float(tipo[5:-1]))
    elif tipo == "deriva_0a2s":
        for i in range(n): mover(i, 2.0 * i / max(1, n - 1))
    elif tipo == "3_linhas_+1.5s":
        i0 = _bloco_medido(medidas, mid, 3, n)
        for i in range(i0, min(n, i0 + 3)): mover(i, 1.5)
    elif tipo == "metade_final_+1.2s":
        for i in range(mid, n): mover(i, 1.2)
    elif tipo == "trecho_trocado":
        a, b = mid, min(n - 1, mid + 4)
        # v3.2: trocar duas linhas de texto quase igual (refrão) não muda o vídeo; escolhe um par diferente
        def parecidas(p, q):
            cp = {w for w, _ in r[p][2]}
            return sum(1 for w, _ in r[q][2] if w in cp) >= 0.6 * min(len(r[p][2]), len(r[q][2]))
        for a2 in list(range(mid, n - 4)) + list(range(mid - 1, -1, -1)):
            if not parecidas(a2, a2 + 4) and (not medidas or (a2 in medidas and a2 + 4 in medidas)):
                a, b = a2, a2 + 4
                break
        ta, tb = r[a][0], r[b][0]
        mover(a, tb - ta); mover(b, ta - tb)
        r[a], r[b] = r[b], r[a]
    elif tipo == "refrao_adiantado_2s":
        i0 = _bloco_medido(medidas, n // 3, 4, n)
        for i in range(i0, min(n, i0 + 4)): mover(i, -2.0)
    return [(t, x_, [tuple(w) for w in ws]) for t, x_, ws in r]


SEMENTES_20 = (11, 23, 37, 51, 77, 89, 97, 101, 113, 127)


def bateria(linhas, palavras, sementes=(11, 23, 37, 51, 77)):
    """Roda os 11 tipos de teste. Só faz sentido numa música cuja letra original foi aprovada."""
    res = []
    base = avaliar(linhas, palavras)
    medidas = {i for i, p in enumerate(base.get("por_linha") or []) if p.get("erro") is not None}
    for sd in sementes:
        for t in TIPOS_TESTE:
            if sd != sementes[0] and t != "jitter_0.3s":
                continue   # só o jitter é aleatório; os outros são iguais em toda semente
            o = avaliar(mutar(linhas, t, sd, medidas), palavras)
            esp = "aprovada" if t in DEVE_APROVAR else "reprovada"
            ok = o["status"] == esp or (esp == "reprovada" and o["status"] == "inconclusiva")
            res.append({"teste": t, "semente": sd, "esperado": esp, "obtido": o["status"], "acertou": ok,
                        "dentro_1_0s": o.get("dentro_1_0s"), "atraso": o.get("atraso_whisper_s")})
    return res


def avaliar_com_bateria(linhas, palavras):
    """v3.2 (o titular do canal 23/12: "teste 20 vezes a sincronia"): aprovação só vale se o validador também pegar
    os erros de propósito nestes dados: 20 testes (10 tremidas de até 0,3 s e +0,5 s que devem passar;
    9 tipos de erro que devem reprovar). Se errar algum, a aprovação não vale."""
    out = avaliar(linhas, palavras)
    if out.get("status") != "aprovada":
        return out
    res = bateria(linhas, palavras, SEMENTES_20)
    falhas = ["%s/%d" % (r["teste"], r["semente"]) for r in res if not r["acertou"]]
    out["bateria"] = {"acertos": len(res) - len(falhas), "total": len(res), "falhas": falhas[:6]}
    if falhas:
        out["status"] = "reprovada"
        out.setdefault("fora", []).insert(0, "teste de sabotagem: %d de %d erros de propósito não foram pegos" % (
            len(falhas), len(res)))
    return out


def audio(ffmpeg, caminho):
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", caminho, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def voz_separada(pasta):
    """24/12: voz que o motor separou (voice.npy, 44,1 kHz). original − instrumental deixa resto de bateria e
    guitarra e o Whisper entendia pouco (TKO, Fullgás, Julia, Killing, Bruise Violet). Mono 16 kHz ou None."""
    import numpy as np
    p = os.path.join(pasta, "voice.npy")
    if not os.path.exists(p):
        return None
    try:
        v = np.load(p, mmap_mode="r")
        if v.ndim == 2:
            v = v.mean(axis=0 if v.shape[0] <= 2 else 1)
        v = np.ascontiguousarray(v, dtype=np.float32)
        n_out = int(len(v) * SR / 44100)
        X = np.fft.rfft(v)
        y = np.fft.irfft(X[: n_out // 2 + 1], n_out).astype(np.float32) * (n_out / len(v))
        pico = float(np.max(np.abs(y))) or 1.0
        return y / pico * 0.9
    except Exception:
        return None


def voz(pasta, ffmpeg):
    import numpy as np
    sep = voz_separada(pasta)
    if sep is not None:
        return sep
    a = audio(ffmpeg, os.path.join(pasta, "original.mp3"))
    b = audio(ffmpeg, os.path.join(pasta, "instrumental.wav"))
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    g = float(np.dot(a[::7], b[::7]) / max(1e-9, np.dot(b[::7], b[::7])))
    v = (a - g * b).astype(np.float32)
    pico = float(np.max(np.abs(v))) or 1.0
    return v / pico * 0.9


def achar_modelo(lab, pedido):
    if pedido:
        return pedido
    cands = [os.path.dirname(p) for p in glob.glob(os.path.join(lab, "modelos_sync", "**", "model.bin"), recursive=True)]
    for prefer in ("small", "base", "medium", ""):
        for c in cands:
            if prefer in c.lower():
                return c
    return "base"


def validar(pasta, ffmpeg, modelo, variante=""):
    """variante "" = medição padrão; "b" = segunda escuta independente (busca mais larga + filtro de voz),
    usada pela autocorreção para repetir o teste antes de decidir (auto_sync.py)."""
    from faster_whisper import WhisperModel
    t0 = time.time()
    linhas = linhas_ass(os.path.join(pasta, "letra.ass"))
    lingua = rino_comum.idioma(" ".join(t for _, t, _ in linhas))
    m = WhisperModel(modelo, device="cpu", compute_type="int8", cpu_threads=max(1, (os.cpu_count() or 2) - 1))
    segs, info = m.transcribe(voz(pasta, ffmpeg), language=lingua, word_timestamps=True,
                              beam_size=5 if variante == "b" else 1,
                              condition_on_previous_text=False, vad_filter=(variante == "b"))
    palavras = [(w.start, w.end, w.word) for s in segs for w in (s.words or [])]
    out = avaliar_com_bateria(linhas, palavras)
    out["palavras"] = [[round(a, 2), round(b, 2), w] for a, b, w in palavras]
    out.update(variante=variante or "a", modelo=os.path.basename(str(modelo)), idioma=getattr(info, "language", ""), idioma_da_letra=lingua,
               palavras_ouvidas=len(palavras), segundos=round(time.time() - t0, 1),
               validado_em=time.strftime("%Y-%m-%dT%H:%M:%S"))
    return out


def reavaliar(pasta):
    sj = os.path.join(pasta, "sync_asr.json")
    ant = json.load(open(sj, encoding="utf-8"))
    if not ant.get("palavras"):
        raise ValueError("sem palavras gravadas")
    linhas = linhas_ass(os.path.join(pasta, "letra.ass"))
    lingua = rino_comum.idioma(" ".join(t for _, t, _ in linhas))
    if lingua and ant.get("idioma") and ant["idioma"] != lingua:
        raise ValueError("transcrição anterior no idioma errado (%s, letra em %s): refazer" % (ant["idioma"], lingua))
    out = avaliar_com_bateria(linhas, [tuple(w) for w in ant["palavras"]])
    for k in ("modelo", "idioma", "palavras_ouvidas", "segundos", "palavras"):
        out[k] = ant.get(k)
    out["idioma_da_letra"] = lingua
    out["validado_em"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    out["reavaliado_de"] = ant.get("validado_em")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--modelo", default="")
    ap.add_argument("--reavaliar", action="store_true", help="recalcula com as palavras já gravadas; refaz se não der")
    ap.add_argument("--bateria", action="store_true", help="estraga a sincronia de 11 jeitos e confere se o validador pega")
    ap.add_argument("--variante", default="", help="b = segunda escuta independente, grava sync_asr_b.json")
    a = ap.parse_args()
    if a.bateria:
        sj = json.load(open(os.path.join(a.pasta, "sync_asr.json"), encoding="utf-8"))
        linhas = linhas_ass(os.path.join(a.pasta, "letra.ass"))
        pal = [tuple(w) for w in sj.get("palavras") or []]
        base = avaliar(linhas, pal)
        res = bateria(linhas, pal) if base["status"] == "aprovada" else []
        out = {"versao": VERSAO, "status_original": base["status"], "testes": res,
               "acertos": sum(1 for r in res if r["acertou"]), "total": len(res),
               "feito_em": time.strftime("%Y-%m-%dT%H:%M:%S")}
        json.dump(out, open(os.path.join(a.pasta, "bateria_sync.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(json.dumps({k: out[k] for k in ("status_original", "acertos", "total")}, ensure_ascii=False))
        return
    lab = os.path.abspath(os.path.join(a.pasta, "..", "..", ".."))
    out = None
    if a.reavaliar:
        try:
            out = reavaliar(a.pasta)
        except Exception as e:
            print("reavaliação impossível (%s); refazendo o reconhecimento" % e, flush=True)
    if a.variante:
        try:
            out = validar(a.pasta, a.ffmpeg, achar_modelo(lab, a.modelo), a.variante)
        except Exception as e:
            out = {"status": "inconclusiva", "versao": VERSAO, "variante": a.variante, "erro": repr(e)[:300]}
        json.dump(out, open(os.path.join(a.pasta, "sync_asr_%s.json" % a.variante), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(json.dumps({k: out.get(k) for k in ("status", "casadas", "linhas", "dentro_1_0s", "erro")}, ensure_ascii=False))
        return
    if out is None:
        try:
            out = validar(a.pasta, a.ffmpeg, achar_modelo(lab, a.modelo))
        except Exception as e:
            out = {"status": "inconclusiva", "versao": VERSAO, "erro": repr(e)[:300],
                   "validado_em": time.strftime("%Y-%m-%dT%H:%M:%S")}
    json.dump(out, open(os.path.join(a.pasta, "sync_asr.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps({k: out.get(k) for k in ("status", "casadas", "linhas", "atraso_whisper_s", "dentro_1_0s",
                                              "max_seguidas_fora", "idioma", "segundos", "erro")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
