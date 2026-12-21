#!/usr/bin/env python3
"""RINO CANTA LAB — aplica o padrão visual aprovado (12/12/2026) às produções existentes.

Para cada música em dados_piloto/faixas/* que já tem vídeo:
  1. guarda a versão atual em <pasta>/versoes/<data>-padrao-aprovado/ (nada é apagado);
  2. garante a capa do álbum (capa_album.jpg; se faltar, busca a arte no iTunes);
  3. refaz Thumb.png (1280x720) e Capa.png (1080x1920) no modelo "Do You Love Me";
  4. refaz Fundo.png e video.mp4 no padrão "Ana Sistersônica" (mesma letra sincronizada do motor);
  5. refaz curto.mp4 (Short/Reel) no modelo aprovado, no mesmo trecho;
  6. grava padrao_relatorio.json. Publicação continua bloqueada até a aprovação no painel.

Uso: python padrao_lab.py --lab <pasta do LAB> --ffmpeg <ffmpeg> [--musica "Shitlist"] [--sem-video]
"""
import argparse, csv, glob, json, os, shutil, subprocess, sys, time, urllib.parse

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import artes_padrao  # noqa: E402
from PIL import Image  # noqa: E402

ARQS = ["Thumb.png", "Capa.png", "Fundo.png", "video.mp4", "curto.mp4", "artes_rino_rock.json", "letra_padrao.ass", "abertura.png"]


def ficha(pasta):
    p = os.path.join(pasta, "ficha.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                return (row.get("musica") or "").strip(), (row.get("artista") or "").strip(), (row.get("album") or "").strip()
    return "", "", ""


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def capa_album(pasta, titulo, artista):
    for n in ["capa_album.jpg", "capa_album.png", "capa_album.jpeg"]:
        if os.path.exists(os.path.join(pasta, n)):
            return os.path.join(pasta, n), "arquivo da pasta"
    q = urllib.parse.quote("%s %s" % (artista, titulo))
    try:
        js = subprocess.run(["curl", "-fsSL", "--max-time", "20",
                             "https://itunes.apple.com/search?media=music&entity=song&limit=5&term=" + q],
                            capture_output=True, check=True).stdout
        res = json.loads(js.decode("utf-8")).get("results", [])
        for r in res:
            if artista.lower().split()[0] in (r.get("artistName", "").lower()):
                url = r.get("artworkUrl100", "").replace("100x100bb", "1000x1000bb")
                if url:
                    dest = os.path.join(pasta, "capa_album.jpg")
                    subprocess.run(["curl", "-fsSL", "--max-time", "30", "-o", dest, url], check=True)
                    json.dump({"origem": "iTunes Search API (arte do álbum)", "album": r.get("collectionName"),
                               "url": url}, open(os.path.join(pasta, "capa_album_origem.json"), "w"), ensure_ascii=False, indent=2)
                    return dest, "iTunes: %s" % r.get("collectionName")
    except Exception as e:  # sem rede ou sem resultado
        log("  capa do álbum não encontrada no iTunes:", e)
    return None, "sem capa do álbum"


def guardar_versao(pasta):
    d = os.path.join(pasta, "versoes", time.strftime("%Y%m%d-%H%M%S") + "-padrao-aprovado")
    os.makedirs(d, exist_ok=True)
    copiados = []
    for n in ARQS:
        p = os.path.join(pasta, n)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(d, n)); copiados.append(n)
    json.dump({"acao": "padrao_aprovado", "descricao": "Antes de aplicar o padrão visual aprovado em 12/12/2026",
               "criado_em": time.strftime("%Y-%m-%dT%H:%M:%S"), "arquivos": copiados},
              open(os.path.join(d, "manifesto.json"), "w"), ensure_ascii=False, indent=2)
    return d


def processar(pasta, kit, fontes, ffmpeg, sem_video):
    titulo, artista, _ = ficha(pasta)
    if not titulo or not artista:
        log("  pulando (ficha sem música/artista):", pasta); return None
    log("==", titulo, "—", artista)
    rel = {"musica": titulo, "artista": artista, "modelo": "padrao-aprovado-2026-12-12", "etapas": {}}
    rel["versao_anterior"] = guardar_versao(pasta)
    capa, origem = capa_album(pasta, titulo, artista)
    rel["capa_do_disco"] = origem
    capa_img = Image.open(capa) if capa else Image.open(os.path.join(kit, "fundos", "fundo-quadrado-logo-mascote.png"))
    artes_padrao.avisos.clear()
    artes_padrao.thumbnail(kit, titulo, artista, capa_img, fontes).save(os.path.join(pasta, "Thumb.png"))
    p = artes_padrao.poster(kit, titulo, artista, capa_img, fontes, True)
    p.resize((1080, 1920), Image.LANCZOS).convert("RGB").save(os.path.join(pasta, "Capa.png"))
    artes_padrao.poster(kit, titulo, artista, capa_img, fontes, False).save(os.path.join(pasta, "Capa_short.png"))
    rel["etapas"]["artes"] = {"ok": True, "avisos": sorted(set(artes_padrao.avisos))}
    log("  thumbnail e capa prontas")
    py = sys.executable
    if not sem_video:
        t0 = time.time()
        r = subprocess.run([py, os.path.join(AQUI, "video_padrao.py"), "--pasta", pasta, "--kit", kit, "--ffmpeg", ffmpeg],
                           capture_output=True, text=True)
        rel["etapas"]["video"] = {"ok": r.returncode == 0, "segundos": round(time.time() - t0),
                                  "saida": (r.stdout or "")[-400:], "erro": (r.stderr or "")[-800:]}
        log("  vídeo:", "ok" if r.returncode == 0 else "ERRO " + (r.stderr or "")[-300:])
    tr = {"inicio": 30.0, "duracao": 15.0}
    if os.path.exists(os.path.join(pasta, "curto_trecho.json")):
        tr.update(json.load(open(os.path.join(pasta, "curto_trecho.json"))))
    if os.path.exists(os.path.join(pasta, "video.mp4")):
        t0 = time.time()
        r = subprocess.run([py, os.path.join(AQUI, "short_padrao.py"), "--capa", os.path.join(pasta, "Capa.png"),
                            "--video", os.path.join(pasta, "video.mp4"), "--audio", os.path.join(pasta, "instrumental.wav"),
                            "--inicio", str(tr["inicio"]), "--duracao", str(tr["duracao"]),
                            "--saida", os.path.join(pasta, "curto.mp4"), "--ffmpeg", ffmpeg],
                           capture_output=True, text=True)
        rel["etapas"]["short"] = {"ok": r.returncode == 0, "segundos": round(time.time() - t0), "erro": (r.stderr or "")[-800:]}
        log("  short:", "ok" if r.returncode == 0 else "ERRO " + (r.stderr or "")[-300:])
    # conferência automática total (sync, formatos, thumb, Short e padrão visual)
    try:
        import conferir_lab
        c = conferir_lab.conferir(pasta, kit, ffmpeg, True)
        rel["conferencia"] = {"ok": c["ok"], "resumo": c["resumo"]}
        log("  conferência:", c["resumo"])
    except Exception as e:
        rel["conferencia"] = {"ok": False, "resumo": "erro na conferência: %r" % e}
        log("  conferência: ERRO", e)
    # o painel usa o começo da "variante" (antes do "—") como gênero quando a ficha não tem gênero:
    # preserva o gênero que já estava lá
    genero_ant = ""
    try:
        genero_ant = json.load(open(os.path.join(pasta, "artes_rino_rock.json"), encoding="utf-8")).get("variante", "").split("—")[0].strip()
    except Exception:
        pass
    if not genero_ant or genero_ant.lower().startswith("padr"):
        genero_ant = "ROCK"
    json.dump({"status": "rascunho para revisão", "variante": genero_ant + " — padrão do canal v3 (thumb Do You Love Me, karaokê Ana Sistersônica, Short = pôster com CTA + recorte do karaokê)",
               "gerador": "padrao_lab.py", "capa_do_disco": origem, "fontes": ["Anton (OFL)", "Montserrat (OFL)"],
               "publicacao": False}, open(os.path.join(pasta, "artes_rino_rock.json"), "w"), ensure_ascii=False, indent=2)
    json.dump(rel, open(os.path.join(pasta, "padrao_relatorio.json"), "w"), ensure_ascii=False, indent=2)
    return rel


def novos_para_padrao(lab, min_idade=120):
    """Pastas de links novos (depois de .auto_desde) com produção do motor concluída e sem o padrão aplicado."""
    import sqlite3
    marca = os.path.join(lab, ".auto_desde")
    if not os.path.exists(marca):
        return set()
    desde = float(open(marca).read().strip() or 0)
    out = set()
    incluidas = set()
    for n in (".auto_incluir", "auto_incluir.txt"):
        incl = os.path.join(lab, n)
        if os.path.exists(incl):
            incluidas |= set(w for l in open(incl).read().splitlines() for w in l.split("#")[0].split())
    try:
        c = sqlite3.connect("file:%s?mode=ro" % os.path.join(lab, "dados_piloto", "fila.sqlite3"), uri=True, timeout=10)
        rows = c.execute("SELECT id, folder, status, start FROM jobs").fetchall()
        c.close()
    except Exception:
        return out
    for jid, folder, status, start in rows:
        if not folder or status in ("queued", "running", "review", "paused"):
            continue
        # 20/12: jobs.start é o início do trecho do Short, não a data do link; usa a data da pasta.
        import conferir_lab
        if conferir_lab.criada_em(folder) < desde and jid not in incluidas:
            continue
        v, rel = os.path.join(folder, "video.mp4"), os.path.join(folder, "padrao_relatorio.json")
        if not os.path.exists(v) or not os.path.exists(os.path.join(folder, "letra.ass")):
            continue
        if time.time() - os.path.getmtime(v) < min_idade:
            continue
        if os.path.exists(rel) and os.path.getmtime(rel) >= os.path.getmtime(v) - 5:
            continue
        out.add(os.path.realpath(folder))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--musica", default="")
    ap.add_argument("--pasta", default="", help="refaz só esta pasta de faixa (caminho completo)")
    ap.add_argument("--sem-video", action="store_true")
    ap.add_argument("--novos", action="store_true",
                    help="só links colados depois de .auto_desde cuja produção do motor terminou e ainda não tem o padrão aplicado")
    a = ap.parse_args()
    novos = novos_para_padrao(a.lab) if a.novos else None
    if a.novos and not novos:
        return
    kit = os.path.join(a.lab, "assets_rino_padrao")
    fontes = os.path.join(kit, "fontes")
    total = []
    for pasta in sorted(glob.glob(os.path.join(a.lab, "dados_piloto", "faixas", "*"))):
        if not os.path.isdir(pasta):
            continue
        if not all(os.path.exists(os.path.join(pasta, n)) for n in ["video.mp4", "letra.ass", "instrumental.wav"]):
            continue
        if a.musica and a.musica.lower() not in ficha(pasta)[0].lower():
            continue
        if a.pasta and os.path.realpath(pasta) != os.path.realpath(a.pasta):
            continue
        if novos is not None and os.path.realpath(pasta) not in novos:
            continue
        try:
            r = processar(pasta, kit, fontes, a.ffmpeg, a.sem_video)
            if r:
                total.append(r)
        except Exception as e:
            log("  ERRO em", pasta, repr(e))
            total.append({"pasta": pasta, "erro": repr(e)})
    json.dump(total, open(os.path.join(a.lab, "padrao_lab_relatorio.json"), "w"), ensure_ascii=False, indent=2)
    ok = sum(1 for r in total if "erro" not in r and all(e.get("ok") for e in r.get("etapas", {}).values()))
    log("FIM: %d de %d músicas refeitas sem erro." % (ok, len(total)))


if __name__ == "__main__":
    main()
