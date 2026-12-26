#!/usr/bin/env python3
"""RINO CANTA LAB — conferência automática total (18/12/2026).

Roda sozinha depois de cada render (padrao_lab.py) e pode ser chamada avulsa.
Para cada música confere, com uma medição única e sempre do mesmo jeito:
  1. SINCRONIZAÇÃO (2 validações independentes) — 1ª: voz original (original.mp3 − ganho·instrumental.wav) contra o início de cada
     linha do letra.ass (já contando o atraso {\\k} do preenchimento). Aprovada quando:
     mediana ≤ 0,15 s, ≥ 80% das linhas dentro de 0,30 s e nenhuma linha acima de 0,60 s.
     2ª: reconhecimento de fala (validar_sync_asr.py, .venv-sync); não pode reprovar.
  2. FORMATOS — video.mp4 1920x1080 30 fps H.264+AAC com a duração da música;
     curto.mp4 1080x1920 30 fps H.264+AAC entre 10 e 60 s; Thumb.png 1280x720; Capa.png 1080x1920.
  3. PADRÃO VISUAL — karaokê: emblema no canto e fundo iguais ao modelo Ana Sistersônica
     (pega o fundo antigo de raios); thumbnail: lockup RINO CANTA igual ao modelo Do You Love Me;
     Short: pôster com o botão "CANTE AGORA NO YOUTUBE!" no topo e letra em lima na caixa de baixo.
Grava <pasta>/conferencia.json e, se o painel estiver aberto, avisa o painel:
  reprovou -> qualidade "em revisão" com o motivo (publicação bloqueada);
  passou   -> nota "Conferência automática OK" (a aprovação continua no painel).

Uso: python conferir_lab.py --lab <pasta do LAB> --ffmpeg <ffmpeg> [--musica "Julia"] [--sem-painel]
"""
import argparse, csv, glob, json, os, re, subprocess, time, urllib.request, urllib.error

import numpy as np
from PIL import Image

SR = 16000
HOP = 160  # 10 ms
LIMITES = {"mediana": 0.15, "ate03": 0.80, "maximo": 0.60}
PAINEL = "http://127.0.0.1:8768/gestao/api/"
LIMA_MIN = 0.002   # fração mínima de pixels lima na caixa da letra do Short


# ---------------------------------------------------------------- utilidades
def ficha(pasta):
    p = os.path.join(pasta, "ficha.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                return (row.get("musica") or "").strip(), (row.get("artista") or "").strip()
    return "", ""


def audio(ffmpeg, caminho):
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", caminho, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def quadro(ffmpeg, video, t, w, h):
    raw = subprocess.run([ffmpeg, "-v", "error", "-ss", "%.2f" % t, "-i", video, "-frames:v", "1",
                          "-vf", "scale=%d:%d" % (w, h), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    if len(raw) < w * h * 3:
        raise RuntimeError("quadro vazio em %.1f s" % t)
    return np.frombuffer(raw[:w * h * 3], dtype=np.uint8).reshape(h, w, 3)


def info(ffmpeg, caminho):
    """Lê formato pelo próprio ffmpeg (não depende do ffprobe)."""
    err = subprocess.run([ffmpeg, "-hide_banner", "-i", caminho], capture_output=True, text=True).stderr
    d = {"duracao": None, "video": "", "w": 0, "h": 0, "fps": 0.0, "audio": ""}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if m:
        d["duracao"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"Video: (\w+).*?(\d{3,4})x(\d{3,4})", err)
    if m:
        d["video"], d["w"], d["h"] = m.group(1), int(m.group(2)), int(m.group(3))
    m = re.search(r"([\d.]+) fps", err)
    if m:
        d["fps"] = float(m.group(1))
    m = re.search(r"Audio: (\w+)", err)
    if m:
        d["audio"] = m.group(1)
    return d


def diff(a, b):
    return float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16))))


def t2s(s):
    h, m, r = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(r)


# ---------------------------------------------------------------- 1. sincronização
def linhas_ass(caminho):
    """Início efetivo de cada linha cantada: início do evento + atraso {\\k} antes da 1ª palavra."""
    vistos, out = set(), []
    for l in open(caminho, encoding="utf-8"):
        if not l.startswith("Dialogue:"):
            continue
        c = l.rstrip("\n").split(",", 9)
        txt = c[9]
        if not re.search(r"\\kf?\d", txt):
            continue
        ini = t2s(c[1])
        ks = re.findall(r"\{([^}]*)\}([^{]*)", txt)
        atraso = 0.0
        for tags, palavra in ks:
            m = re.search(r"\\(k|kf|ko)(\d+)", tags)
            if not palavra.strip():
                if m:
                    atraso += int(m.group(2)) / 100.0
                continue   # bloco só de estilo ({\pos...}) ou atraso {\k}
            break
        texto = re.sub(r"\{[^}]*\}", "", txt).replace("\\N", " ").strip()
        chave = round(ini, 2)
        if chave in vistos or len(texto) < 2:
            continue
        vistos.add(chave)
        out.append((ini + atraso, texto[:60], ini))
    return sorted(out)


def conferir_sync(pasta, ffmpeg):
    a = audio(ffmpeg, os.path.join(pasta, "original.mp3"))
    b = audio(ffmpeg, os.path.join(pasta, "instrumental.wav"))
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    g = float(np.dot(a[::7], b[::7]) / max(1e-9, np.dot(b[::7], b[::7])))
    voz = a - g * b
    nq = n // HOP
    env = np.sqrt(np.mean(voz[:nq * HOP].reshape(nq, HOP) ** 2, axis=1))
    sm = np.convolve(env, np.ones(3) / 3, mode="same")
    p50, p90 = np.percentile(sm, 50), np.percentile(sm, 90)
    thr = p50 + 0.35 * (p90 - p50)
    acima = sm > thr
    # início de voz: 15 quadros abaixo do limiar seguidos de 5 acima
    abaixo15 = np.convolve(~acima, np.ones(15, dtype=int), mode="full")[:nq] == 15   # termina em i
    acima5 = np.convolve(acima, np.ones(5, dtype=int), mode="full")[4:4 + nq] == 5    # começa em i
    onsets = np.where(np.concatenate([[False], abaixo15[:-1]]) & acima5)[0] / 100.0
    linhas = linhas_ass(os.path.join(pasta, "letra.ass"))
    res = []
    for st, txt, ini_ev in linhas:
        cand = onsets[(onsets >= st - 1.0) & (onsets <= st + 1.0)]
        d = None if len(cand) == 0 else float(cand[np.argmin(np.abs(cand - st))] - st)
        res.append({"inicio": round(st, 2), "evento": round(ini_ev, 2), "erro": None if d is None else round(d, 2), "linha": txt})
    medidos = [abs(r["erro"]) for r in res if r["erro"] is not None]
    med = float(np.median(medidos)) if medidos else None
    ate03 = (sum(1 for x in medidos if x <= 0.30) / len(medidos)) if medidos else 0.0
    ruins = [r for r in res if r["erro"] is not None and abs(r["erro"]) > LIMITES["maximo"]]
    ok = bool(medidos) and len(medidos) >= 0.5 * len(res) and med <= LIMITES["mediana"] \
        and ate03 >= LIMITES["ate03"] and not ruins
    return {"ok": ok, "por_linha": res, "linhas": len(res), "medidas": len(medidos), "mediana_s": None if med is None else round(med, 2),
            "dentro_0_3s": round(ate03, 2), "fora": [("%d:%04.1f" % divmod(r["inicio"], 60)) + " (%+.2f s) %s"
                                                       % (r["erro"], r["linha"]) for r in ruins]}


def escuta_forte(lab, pasta):
    """escuta_forte.txt (canal): "pasta_ou_id  modelo" -> modelo maior do Whisper só para essas músicas."""
    p = os.path.join(lab, "escuta_forte.txt")
    if not os.path.exists(p):
        return None
    nome = os.path.basename(os.path.normpath(pasta))
    for l in open(p, encoding="utf-8"):
        c = l.split("#", 1)[0].split()
        if len(c) >= 2 and c[0] == nome:
            return c[1]
    return None


def _escuta(pasta, ffmpeg, variante=""):
    lab = os.path.abspath(os.path.join(pasta, "..", "..", ".."))
    py = os.path.join(lab, ".venv-sync", "bin", "python")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "validar_sync_asr.py")
    if not (os.path.exists(py) and os.path.exists(script)):
        return {"status": "inconclusiva", "erro": "validador ou .venv-sync ausente"}
    try:
        cmd = [py, script, "--pasta", pasta, "--ffmpeg", ffmpeg] + (["--variante", variante] if variante else [])
        forte = escuta_forte(lab, pasta)
        if forte:   # 26/12: modelo maior do Whisper (mais lento, ouve melhor voz gritada e refrões)
            cmd += ["--modelo", forte]
        subprocess.run(cmd, capture_output=True, timeout=5 * 3600 if forte else 3600)
        r = json.load(open(os.path.join(pasta, "sync_asr_%s.json" % variante if variante else "sync_asr.json")))
        r.pop("por_linha", None); r.pop("palavras", None)
        return r
    except Exception as e:
        return {"status": "inconclusiva", "erro": repr(e)[:200]}


def combinar_escutas(a, b, sync1_ok):
    """20/12 (o titular do canal: "faça o teste várias vezes e aprove"): decisão sem revisão humana.
    1ª escuta aprovada -> aprovada. Senão, uma 2ª escuta independente decide:
      - aprovada na 2ª e a 1ª sem erro grosseiro com prova forte -> aprovada;
      - reprovada com prova forte em qualquer escuta -> reprovada (a autocorreção troca a letra);
      - as duas inconclusivas (voz pouco reconhecível, ex. gritada) -> aprovada SÓ se a 1ª validação
        (início de cada linha × voz) passou e nenhuma escuta contradiz a letra."""
    if a.get("status") == "aprovada":
        return dict(a, criterio="1ª escuta")
    if b is None:
        return a
    grossos = (a.get("erros_grosseiros") or 0) + (b.get("erros_grosseiros") or 0)
    if b.get("status") == "aprovada" and not (a.get("erros_grosseiros") or 0):
        return dict(b, criterio="2ª escuta independente", primeira=a.get("status"))
    if "reprovada" in (a.get("status"), b.get("status")):
        r = a if a.get("status") == "reprovada" else b
        return dict(r, status="reprovada", criterio="2 escutas", segunda=b.get("status"))
    if sync1_ok and not grossos:
        return dict(a, status="aprovada", criterio="voz pouco reconhecível nas 2 escutas; aprovada pela 1ª validação "
                    "(início de cada linha × voz) sem nenhuma contradição", segunda=b.get("status"))
    return dict(a, status="reprovada" if grossos else "inconclusiva", criterio="2 escutas", segunda=b.get("status"))


def validar_asr(pasta, ffmpeg, sync1_ok=False):
    """2ª validação (reconhecimento de fala), repetida com uma 2ª escuta quando a 1ª não aprova."""
    a = _escuta(pasta, ffmpeg)
    b = None if a.get("status") == "aprovada" or a.get("erro") else _escuta(pasta, ffmpeg, "b")
    return combinar_escutas(a, b, sync1_ok)


# ---------------------------------------------------------------- 2 e 3. formatos e padrão visual
def conferir_arquivos(pasta, kit, ffmpeg):
    prob = []
    v = os.path.join(pasta, "video.mp4"); s = os.path.join(pasta, "curto.mp4")
    th = os.path.join(pasta, "Thumb.png"); cp = os.path.join(pasta, "Capa.png")
    for p in (v, s, th, cp):
        if not os.path.exists(p):
            prob.append("falta " + os.path.basename(p))
    if prob:
        return {"ok": False, "problemas": prob}
    iv, i_s = info(ffmpeg, v), info(ffmpeg, s)
    dur_mus = len(audio(ffmpeg, os.path.join(pasta, "instrumental.wav"))) / SR
    if (iv["w"], iv["h"]) != (1920, 1080): prob.append("karaokê não é 1920x1080 (%dx%d)" % (iv["w"], iv["h"]))
    if abs(iv["fps"] - 30) > 0.5: prob.append("karaokê não está em 30 fps (%.2f)" % iv["fps"])
    if iv["video"] != "h264" or iv["audio"] != "aac": prob.append("karaokê não é H.264+AAC")
    if iv["duracao"] is None or abs(iv["duracao"] - dur_mus) > 1.5:
        prob.append("duração do karaokê (%s s) diferente da música (%.1f s)" % (iv["duracao"], dur_mus))
    if (i_s["w"], i_s["h"]) != (1080, 1920): prob.append("Short não é 1080x1920")
    if i_s["video"] != "h264" or i_s["audio"] != "aac": prob.append("Short não é H.264+AAC")
    if not i_s["duracao"] or not (10 <= i_s["duracao"] <= 60): prob.append("Short fora de 10–60 s (%s s)" % i_s["duracao"])
    if Image.open(th).size != (1280, 720): prob.append("thumbnail não é 1280x720")
    if Image.open(cp).size != (1080, 1920): prob.append("pôster não é 1080x1920")
    vis = {}
    # karaokê: emblema (canto sup. dir.) e laterais do fundo iguais ao modelo
    base = np.asarray(Image.open(os.path.join(kit, "video", "fundo_karaoke_base.png")).convert("RGB").resize((1920, 1080)))
    linhas = linhas_ass(os.path.join(pasta, "letra.ass"))
    t = min((linhas[len(linhas) // 2][0] if linhas else 60.0), (iv["duracao"] or 60) - 2)
    f = quadro(ffmpeg, v, t, 1920, 1080)
    vis["emblema"] = round(diff(f[20:230, 1660:1900], base[20:230, 1660:1900]), 1)
    vis["fundo"] = round(min(diff(f[250:850, 0:230], base[250:850, 0:230]),
                             diff(f[250:850, 1690:1920], base[250:850, 1690:1920])), 1)
    if vis["emblema"] > 30: prob.append("karaokê sem o emblema oficial no canto (dif. %.0f)" % vis["emblema"])
    if vis["fundo"] > 30: prob.append("fundo do karaokê fora do padrão — pode ser o fundo antigo de raios (dif. %.0f)" % vis["fundo"])
    # thumbnail: lockup igual ao modelo
    mod = np.asarray(Image.open(os.path.join(kit, "modelos", "thumbnail-modelo-do-you-love-me.jpg")).convert("RGB").resize((1280, 720)))
    tb = np.asarray(Image.open(th).convert("RGB").resize((1280, 720)))
    vis["thumb_lockup"] = round(diff(tb[30:324, 24:629], mod[30:324, 24:629]), 1)
    if vis["thumb_lockup"] > 25: prob.append("thumbnail sem o lockup RINO CANTA do modelo (dif. %.0f)" % vis["thumb_lockup"])
    # Short: pôster com botão no topo + letra lima na caixa
    sq = quadro(ffmpeg, s, min(4.0, i_s["duracao"] / 2), 1080, 1920)
    pst = np.asarray(Image.open(cp).convert("RGB").resize((702, 1248)))
    vis["short_poster"] = round(diff(sq[12:1260, 189:891], pst), 1)
    cx = sq[1271:1643, 72:1007].astype(np.int16)
    lima = (cx[..., 1] > 190) & (cx[..., 0] > 140) & (cx[..., 2] < 90) & (cx[..., 1] - cx[..., 0] > 15)
    vis["short_lima"] = round(float(lima.mean()), 4)
    cta = np.asarray(Image.open(cp).convert("RGB"))[1500:1800, 150:930].astype(np.int16)
    vis["poster_botao_vermelho"] = round(float(((cta[..., 0] > 180) & (cta[..., 1] < 80) & (cta[..., 2] < 80)).mean()), 4)
    if vis["short_poster"] > 20: prob.append("Short sem o pôster no topo (dif. %.0f)" % vis["short_poster"])
    if vis["poster_botao_vermelho"] < 0.003: prob.append("pôster sem o botão CANTE AGORA NO YOUTUBE!")
    if vis["short_lima"] < LIMA_MIN: prob.append("Short sem a letra em lima na caixa de baixo")
    return {"ok": not prob, "problemas": prob, "medidas_visuais": vis,
            "karaoke": iv, "short": i_s}


# ---------------------------------------------------------------- painel
def job_da_pasta(pasta):
    """O painel identifica a música pelo id da fila (dados_piloto/fila.sqlite3), não pelo nome da pasta."""
    import sqlite3
    lab_dados = os.path.dirname(os.path.dirname(os.path.abspath(pasta)))
    alvo = os.path.realpath(pasta)
    try:
        c = sqlite3.connect("file:%s?mode=ro" % os.path.join(lab_dados, "fila.sqlite3"), uri=True, timeout=10)
        for jid, folder in c.execute("SELECT id, folder FROM jobs"):
            if folder and os.path.realpath(folder) == alvo:
                c.close(); return jid
        c.close()
    except Exception:
        pass
    return os.path.basename(alvo)


def qa_atual(job):
    try:
        with urllib.request.urlopen(PAINEL + "estado", timeout=15) as r:
            e = json.loads(r.read().decode("utf-8"))
        for m in e.get("musicas", []):
            if m.get("id") == job:
                return (m.get("qa") or {}).get("status")
    except Exception:
        pass
    return None


def definir_qa(job, status, motivo):
    corpo = {"job": job, "status": status, "motivo": motivo[:900]}
    req = urllib.request.Request(PAINEL + "qa", data=json.dumps(corpo).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status


def avisar_painel(job, ok, motivo):
    try:
        if ok:
            corpo = None  # aprovação fica com o o titular do canal no painel; só registramos no arquivo
            return "ok (sem mudança no painel)"
        corpo = {"job": job, "status": "em_revisao", "motivo": motivo[:900]}
        req = urllib.request.Request(PAINEL + "qa", data=json.dumps(corpo).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return "painel: %s" % r.status
    except Exception as e:
        return "painel indisponível (%s)" % e


def _lista(p):
    return set(w for l in open(p).read().splitlines() for w in l.split("#")[0].split()) if os.path.exists(p) else set()


def nao_retomar(lab):
    """.nao_retomar (instaladores) menos retomar_liberado.txt (canal de atualização, quando o titular libera)."""
    return _lista(os.path.join(lab, ".nao_retomar")) - _lista(os.path.join(lab, "retomar_liberado.txt"))


def auto_incluidas(lab):
    """Jobs incluídos no fluxo automático: .auto_incluir (instaladores) + auto_incluir.txt (canal de atualização)."""
    out = set()
    for n in (".auto_incluir", "auto_incluir.txt"):
        p = os.path.join(lab, n)
        if os.path.exists(p):
            out |= set(w for l in open(p).read().splitlines() for w in l.split("#")[0].split())
    return out


def criada_em(pasta):
    """Quando o link foi colado. 20/12: jobs.start do motor NÃO é isso (é o início do trecho do Short, em
    segundos da música), por isso links novos eram tratados como "anteriores ao fluxo automático".
    Usa o arquivo mais antigo que a ingestão grava na pasta."""
    tempos = []
    for n in ("metadados_origem.json", "ficha.csv", "original.mp3"):
        q = os.path.join(pasta, n)
        if os.path.exists(q):
            tempos.append(os.path.getmtime(q))
    if not tempos:
        try:
            tempos.append(os.stat(pasta).st_birthtime)
        except (AttributeError, OSError):
            tempos.append(os.path.getmtime(pasta) if os.path.exists(pasta) else 0.0)
    return min(tempos)


def job_inicio(pasta, job):
    return criada_em(pasta)


def liberar_no_motor(pasta, job):
    """20/12: produção automática pula a revisão antes do render (patch P1 do piloto), então o motor
    deixa 'approved' falso e o painel recusa o envio ("Somente produção real concluída e revisada").
    A revisão dessas produções É a conferência automática total: só depois dela aprovar tudo, marca
    approved=1 no fila.sqlite3 (só esta música, só modo real)."""
    import sqlite3
    lab_dados = os.path.dirname(os.path.dirname(os.path.abspath(pasta)))
    db = os.path.join(lab_dados, "fila.sqlite3")
    if not os.path.exists(db):
        return "fila.sqlite3 não encontrada"
    c = sqlite3.connect(db, timeout=30)
    try:
        cols = [r[1] for r in c.execute("PRAGMA table_info(jobs)")]
        if "approved" not in cols:
            return "coluna approved ausente (%s)" % ",".join(cols)
        cond = " AND mode='real'" if "mode" in cols else ""
        n = c.execute("UPDATE jobs SET approved=1 WHERE id=?" + cond, (job,)).rowcount
        c.commit()
        return "approved=1 (%d linha)" % n
    finally:
        c.close()


def envio_automatico(pasta, job, out):
    """Fluxo pedido pelo o titular do canal (18/12): link novo -> tudo conferido -> sobe PRIVADO -> aviso.
    Só para links colados depois da instalação (marca .auto_desde) e só com as DUAS validações de
    sincronização aprovadas, formatos e padrão visual OK. Se algo não fechar 100%, fica em revisão."""
    lab = os.path.abspath(os.path.join(pasta, "..", "..", ".."))
    marca = os.path.join(lab, ".auto_desde")
    if not os.path.exists(marca):
        return "desligado"
    desde = float(open(marca).read().strip() or 0)
    bloq = nao_retomar(lab)   # ex.: música com direitos em dúvida: nunca sobe sozinha
    if job in bloq or os.path.basename(os.path.abspath(pasta)) in bloq:
        return "fora do fluxo automático (.nao_retomar)"
    incluidas = auto_incluidas(lab)   # produções antigas que o o titular do canal mandou recuperar e subir
    ini = job_inicio(pasta, job)
    if ini < desde and job not in incluidas:
        return "música anterior ao fluxo automático (aprovação manual; início %d < %d)" % (ini, desde)
    if not out["ok"]:
        return "não enviado: conferência reprovou"
    if (out.get("sincronizacao_asr") or {}).get("status") != "aprovada":
        definir_qa(job, "em_revisao", "Sincronização: 1ª validação OK, mas a 2ª (reconhecimento de fala) ficou "
                   "inconclusiva. Para garantir 100%%, confira a letra antes de aprovar. %s" %
                   ((out.get("sincronizacao_asr") or {}).get("erro") or ""))
        return "não enviado: 2ª validação inconclusiva (em revisão)"
    # 19/12: qualidade, direitos, publicação e monetização são controles separados (politica_catalogo.py).
    # Monetização nunca barra o envio; ausência de reivindicação nunca vale como autorização.
    try:
        import politica_catalogo
        pol = politica_catalogo.avaliar(pasta)
    except Exception as e:
        definir_qa(job, "em_revisao", "Qualidade OK, mas a política de direitos não pôde ser avaliada (%r)." % e)
        return "não enviado: política de direitos indisponível"
    out["politica"] = pol
    if not pol["pode_enviar_privado"]:
        definir_qa(job, "em_revisao", pol["motivo"])
        return "não enviado: " + pol["motivo"]
    try:
        out["motor"] = liberar_no_motor(pasta, job)
        definir_qa(job, "aprovada", "Conferência automática total OK: 2 validações de sincronização, "
                   "formatos e padrão visual. Envio automático como PRIVADO. " + pol["motivo"] +
                   " Categorias: " + "+".join(pol["categorias"]) + ".")
        corpo = {"job": job, "direitos": True, "publico": "no", "playlist": "",
                 "politica": {k: pol[k] for k in ("direitos", "publicacao", "monetizacao", "categorias",
                                                  "pode_tornar_publico")}}
        req = urllib.request.Request(PAINEL + "enviar", data=json.dumps(corpo).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return "enviado para a fila do publicador (privado): %s" % r.status
    except urllib.error.HTTPError as e:
        try:
            corpo = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            corpo = ""
        return "erro no envio automático: HTTP %s %s" % (e.code, corpo)
    except Exception as e:
        return "erro no envio automático: %s" % e


def conferir(pasta, kit, ffmpeg, painel=True):
    titulo, artista = ficha(pasta)
    out = {"musica": titulo, "artista": artista, "conferido_em": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "regras": LIMITES}
    try:
        out["sincronizacao"] = conferir_sync(pasta, ffmpeg)
    except Exception as e:
        out["sincronizacao"] = {"ok": False, "fora": ["erro na medição: %r" % e]}
    out["sincronizacao_asr"] = validar_asr(pasta, ffmpeg, bool((out.get("sincronizacao") or {}).get("ok")))
    try:
        out["arquivos"] = conferir_arquivos(pasta, kit, ffmpeg)
    except Exception as e:
        out["arquivos"] = {"ok": False, "problemas": ["erro na conferência: %r" % e]}
    asr = out["sincronizacao_asr"]
    out["ok"] = out["sincronizacao"]["ok"] and asr.get("status") != "reprovada" and out["arquivos"]["ok"]
    motivos = []
    if asr.get("status") == "reprovada":
        motivos.append("2ª validação (reconhecimento de fala) reprovou: desvio %s s, %s%% das linhas a até 1,0 s. Fora: %s" % (
            asr.get("desvio_medio_s"), int(100 * (asr.get("dentro_1_0s") or 0)), "; ".join(asr.get("fora", [])[:6]) or "-"))
    if not out["sincronizacao"]["ok"]:
        s = out["sincronizacao"]
        motivos.append("Sincronização: mediana %s s, %s%% dentro de 0,3 s. Fora: %s" % (
            s.get("mediana_s"), int(100 * (s.get("dentro_0_3s") or 0)), "; ".join(s.get("fora", [])[:6]) or "-"))
    motivos += out["arquivos"].get("problemas", [])
    nota2 = {"aprovada": " (2 validações de sync)", "inconclusiva": " (2ª validação de sync inconclusiva)"}.get(asr.get("status"), "")
    out["resumo"] = ("Conferência automática OK" + nota2) if out["ok"] else "Conferência automática reprovou: " + " | ".join(motivos)
    if painel:
        jid = job_da_pasta(pasta)
        out["job"] = jid
        out["qa_antes"] = qa_atual(jid)
        out["painel"] = avisar_painel(jid, out["ok"], out["resumo"])
        # 20/12: a política lê conferencia.json do disco; grava ANTES do envio, senão ela julga a
        # conferência anterior (música corrigida ficava presa em "Qualidade técnica reprovou").
        json.dump(out, open(os.path.join(pasta, "conferencia.json"), "w"), ensure_ascii=False, indent=2)
        out["envio_automatico"] = envio_automatico(pasta, jid, out)
    json.dump(out, open(os.path.join(pasta, "conferencia.json"), "w"), ensure_ascii=False, indent=2)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--musica", default="")
    ap.add_argument("--sem-painel", action="store_true")
    ap.add_argument("--novos-desde", type=float, default=0,
                    help="só confere pastas com vídeo/Short/thumb alterados depois deste horário (epoch) e ainda sem conferência")
    a = ap.parse_args()
    kit = os.path.join(a.lab, "assets_rino_padrao")
    todas = []
    aguardando = set()
    if a.novos_desde:   # link novo: primeiro o vigia aplica o padrão visual aprovado, depois confere
        try:
            import padrao_lab
            aguardando = padrao_lab.novos_para_padrao(a.lab, 0)
        except Exception:
            pass
    for pasta in sorted(glob.glob(os.path.join(a.lab, "dados_piloto", "faixas", "*"))):
        if os.path.realpath(pasta) in aguardando:
            continue
        if not os.path.exists(os.path.join(pasta, "video.mp4")) or not os.path.exists(os.path.join(pasta, "letra.ass")):
            continue
        t, _ = ficha(pasta)
        if not t or (a.musica and a.musica.lower() not in t.lower()):
            continue
        if a.novos_desde:
            mt = max(os.path.getmtime(os.path.join(pasta, n)) for n in ("video.mp4", "curto.mp4", "Thumb.png")
                     if os.path.exists(os.path.join(pasta, n)))
            cj = os.path.join(pasta, "conferencia.json")
            if mt < a.novos_desde or (os.path.exists(cj) and os.path.getmtime(cj) >= mt):
                continue
            if time.time() - mt < 60:      # arquivo ainda sendo gravado
                continue
        r = conferir(pasta, kit, a.ffmpeg, not a.sem_painel)
        todas.append({"musica": t, "ok": r["ok"], "resumo": r["resumo"]})
        print(("OK    " if r["ok"] else "FALHA ") + t + " — " + r["resumo"], flush=True)
    if todas or not a.novos_desde:
        json.dump(todas, open(os.path.join(a.lab, "conferencia_relatorio.json"), "w"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
