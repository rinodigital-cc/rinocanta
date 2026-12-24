#!/usr/bin/env python3
"""RINO CANTA LAB — corrige a identificação (música/artista) das fichas já criadas (19/12/2026).

Casos reais no Mac: "Take Yo' Praise (1975)" (ano no título), "Marina Lima (1984)" / "Fullgás" (música e
artista trocados), "Killing In The Name (Legendado em Português)". Para cada faixa, testa os candidatos
limpos (rino_comum.candidatos) no LRCLIB com a duração do áudio; só corrige quando um registro da MESMA
duração (±3 s) confirma. Nunca mexe em música já publicada sem necessidade: se a ficha já está limpa
e confirmada, não muda nada. Músicas corrigidas que já têm vídeo vão para .refazer_padrao (o vigia
refaz thumb, karaokê e Short com o nome certo; versões antigas guardadas em versoes/).
Uso: python corrigir_identificacao.py --lab <LAB> [--simular]
"""
import argparse, glob, json, os, subprocess, sys, wave

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import rino_comum  # noqa: E402
import letras  # noqa: E402


def duracao(pasta, ffprobe):
    w = os.path.join(pasta, "instrumental.wav")
    if os.path.exists(w):
        with wave.open(w, "rb") as f:
            return f.getnframes() / f.getframerate()
    o = os.path.join(pasta, "original.mp3")
    if os.path.exists(o):
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", o],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip() or 0)
    return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffprobe", default="ffprobe")
    ap.add_argument("--simular", action="store_true")
    a = ap.parse_args()
    refazer = []
    # 24/12: correções conferidas à mão (fichas.txt, pelo canal): "pasta | música | artista"
    fp = os.path.join(a.lab, "fichas.txt")
    manuais = {}
    if os.path.exists(fp):
        for l in open(fp, encoding="utf-8"):
            l = l.split("#", 1)[0]
            c = [x.strip() for x in l.split("|")]
            if len(c) == 3 and all(c):
                manuais[c[0]] = (c[1], c[2])
    for nome, (mu, ar) in manuais.items():
        pasta = os.path.join(a.lab, "dados_piloto", "faixas", nome)
        if os.path.exists(os.path.join(pasta, "ficha.csv")) and not a.simular:
            if letras.corrigir_ficha(pasta, mu, ar, "conferida (fichas.txt)"):
                print("CORRIGE %s  ->  %s — %s (fichas.txt)" % (nome, mu, ar))
                if os.path.exists(os.path.join(pasta, "video.mp4")):
                    refazer.append(os.path.realpath(pasta))
    for pasta in sorted(glob.glob(os.path.join(a.lab, "dados_piloto", "faixas", "*"))):
        if not os.path.exists(os.path.join(pasta, "ficha.csv")) or os.path.basename(pasta) in manuais:
            continue
        _, row = letras.ler_ficha(pasta)
        m, ar = (row.get("musica") or "").strip(), (row.get("artista") or "").strip()
        meta_p = os.path.join(pasta, "metadados_origem.json")
        titulo = json.load(open(meta_p, encoding="utf-8")).get("title", "") if os.path.exists(meta_p) else ""
        limpo = (rino_comum.limpar_titulo(m), rino_comum.limpar_titulo(ar))
        if limpo == (m, ar) and os.path.exists(os.path.join(pasta, "letra.lrc")):
            print("ok      %s — %s" % (m, ar)); continue
        d = duracao(pasta, a.ffprobe)
        if d <= 0:
            print("sem áudio %s — %s (fica para a ingestão)" % (m, ar)); continue
        r, par, erros = rino_comum.buscar_lrclib(m, ar, d, titulo, exigir_sincronizada=False)
        if not r:
            print("SEM CONFIRMAÇÃO %s — %s: %s" % (m, ar, " | ".join(erros[:3]))); continue
        if par == (m, ar):
            print("ok      %s — %s (confirmada, registro %s)" % (m, ar, r.get("id"))); continue
        print("CORRIGE %s — %s  ->  %s — %s (LRCLIB %s, %.0f s)" % (m, ar, par[0], par[1], r.get("id"), d))
        if a.simular:
            continue
        letras.corrigir_ficha(pasta, par[0], par[1], "confirmada no LRCLIB pela duração")
        if os.path.exists(os.path.join(pasta, "video.mp4")):
            refazer.append(os.path.realpath(pasta))
    if refazer and not a.simular:
        p = os.path.join(a.lab, ".refazer_padrao")
        atuais = set(open(p).read().split()) if os.path.exists(p) else set()
        open(p, "w").write("".join(x + "\n" for x in sorted(atuais | set(refazer))))
        print("para refazer o padrão visual:", len(refazer))


if __name__ == "__main__":
    main()
