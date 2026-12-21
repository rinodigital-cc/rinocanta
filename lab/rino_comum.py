#!/usr/bin/env python3
"""RINO CANTA LAB — funções comuns da versão estável (19/12/2026).

Identificação limpa da música (título/artista) e escolha segura da letra sincronizada no LRCLIB.
Causa raiz corrigida: o motor procurava a letra com o título cru do YouTube ("Take Yo' Praise (1975)",
"Killing In The Name (Legendado em Português)") ou com artista e música trocados ("Marina Lima (1984)" /
"Fullgás"), e exigia igualdade exata de título, artista e álbum -> HTTP 404 / "Nenhuma letra compatível".
Agora: limpa o título, testa as duas ordens, compara sem acento/pontuação e não exige o álbum
(o álbum do YouTube quase nunca bate). A duração continua obrigatória (±3 s): garante que a letra
sincronizada é da MESMA gravação.
"""
import difflib, json, math, re, unicodedata
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

UA = "RINO-CANTA-LAB/3.1-estavel (letra sincronizada; uso declarado pelo operador)"
TOL_DURACAO = 3.0

# Marcas que não mudam a letra e atrapalham a busca.
_MARCAS = (r"\b(?:19|20)\d\d\b|live|ao vivo|en vivo|remaster\w*|version|vers[aã]o|edit|mono|stereo|"
           r"hd|hq|4k|high definition|official|oficial|clipe|clip|video|v[ií]deo|audio|[aá]udio|lyrics?|letra|"
           r"legendad[oa]|tradu[cç][aã]o|traduzid[oa]|subtitulad[oa]|sub|karaok[eê]|visualizer|remix(?:ed)?\s*\d*")


def norm(s):
    """Minúsculas, sem acento, sem pontuação, apóstrofos unificados."""
    s = unicodedata.normalize("NFKD", str(s or "")).replace("’", "'").replace("‘", "'").replace("‐", "-")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def limpar_titulo(t):
    t = str(t or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').strip()
    # (1975) [Official Video] (Legendado em Português) (Ao Vivo) ...
    t = re.sub(r"\s*[\(\[\{][^\)\]\}]*(?:%s)[^\)\]\}]*[\)\]\}]" % _MARCAS, "", t, flags=re.I)
    # " - Official Music Video", " | Lyrics", " - Remastered 2011"
    t = re.sub(r"\s+[-|–—]\s+[^-|–—]*(?:%s)[^-|–—]*$" % _MARCAS, "", t, flags=re.I)
    t = re.sub(r"\s+(?:official\s+)?(?:music\s+video|official\s+video|video\s+oficial|clipe\s+oficial|lyric\s+video)\s*$",
               "", t, flags=re.I)
    return " ".join(t.strip(" -|–—\"'").split())


def separar(titulo):
    """Possíveis (música, artista) a partir de um título do YouTube. Devolve as duas ordens quando
    houver separador ("A - B", 'A "B"', "A | B"); a escolha final é feita pela confirmação no LRCLIB."""
    t = str(titulo or "").replace("“", '"').replace("”", '"')
    m = re.match(r'^\s*(.+?)\s+"([^"]+)"\s*(.*)$', t)
    if m:
        artista, musica = limpar_titulo(m.group(1)), limpar_titulo(m.group(2))
        return [(musica, artista), (artista, musica)]
    partes = re.split(r"\s+[-–—|]\s+", t, maxsplit=1)
    if len(partes) == 2:
        a, b = limpar_titulo(partes[0]), limpar_titulo(partes[1])
        if a and b:
            return [(b, a), (a, b)]   # o padrão mais comum no YouTube é "Artista - Música"
    return []


def parecido(a, b, minimo=0.86):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    tira = lambda s: re.sub(r"^(the|os|as|o|a|los|las|el|la) ", "", s)
    if tira(a) == tira(b):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= minimo


def candidatos(musica, artista, titulo_origem=""):
    """Pares (música, artista) a testar, do mais provável ao menos provável, sem repetição."""
    out = []
    def add(m, a):
        m, a = limpar_titulo(m), limpar_titulo(a)
        if m and a and (norm(m), norm(a)) not in [(norm(x), norm(y)) for x, y in out]:
            out.append((m, a))
    add(musica, artista)
    add(artista, musica)          # artista e música trocados na ficha
    for t in (titulo_origem, musica if not (artista or "").strip() else ""):
        for m, a in separar(t):   # 20/12: ficha com "Artista - Música (Ao Vivo)" no título e artista vazio
            add(m, a)
    return out


def _fetch_padrao(url):
    with urlopen(Request(url, headers={"User-Agent": UA}), timeout=20) as r:
        u = urlparse(r.geturl())
        if u.hostname != "lrclib.net" or u.scheme != "https":
            raise ValueError("Redirecionamento de fonte inesperado.")
        data = r.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("Resposta excessiva.")
        return json.loads(data)


def confere_registro(r, musica, artista, duracao, exigir_sincronizada=True):
    """Motivo da recusa, ou None se o registro do LRCLIB é desta música e desta gravação."""
    if not isinstance(r, dict):
        return "registro inválido"
    if r.get("instrumental"):
        return "registro instrumental"
    if exigir_sincronizada and not (r.get("syncedLyrics") or "").strip():
        return "sem letra sincronizada"
    try:
        d = float(r.get("duration") or 0)
    except (TypeError, ValueError):
        d = 0
    if not math.isfinite(d) or abs(d - duracao) > TOL_DURACAO:
        return "duração %.0f s ≠ áudio %.0f s" % (d, duracao)
    # 20/12: "Blues da Piedade (Ao Vivo)" e "Blues da Piedade - Ao Vivo" são a mesma música que "Blues da Piedade";
    # a gravação certa já é garantida pela duração (±3 s).
    if not (parecido(r.get("trackName"), musica) or parecido(limpar_titulo(r.get("trackName") or ""), limpar_titulo(musica))):
        return "título '%s' ≠ '%s'" % (r.get("trackName"), musica)
    if not parecido(r.get("artistName"), artista, 0.8):
        return "artista '%s' ≠ '%s'" % (r.get("artistName"), artista)
    return None


def buscar_lrclib(musica, artista, duracao, titulo_origem="", fetch=None, exigir_sincronizada=True):
    """Procura a letra no LRCLIB testando os candidatos. Devolve (registro, (musica, artista), erros)."""
    fetch = fetch or _fetch_padrao
    erros, vistos = [], set()
    for m, a in candidatos(musica, artista, titulo_origem):
        consultas = [("exata", "https://lrclib.net/api/get?" + urlencode(
                         {"track_name": m, "artist_name": a, "duration": round(duracao)})),
                     ("busca", "https://lrclib.net/api/search?" + urlencode({"track_name": m, "artist_name": a}))]
        for nome, url in consultas:
            try:
                res = fetch(url)
            except Exception as e:          # 404 da consulta exata é normal: segue para a busca
                erros.append("%s/%s (%s): %s" % (m, a, nome, e))
                continue
            regs = res if isinstance(res, list) else [res]
            def dist(r):
                try:
                    return abs(float(r.get("duration")) - duracao)
                except Exception:
                    return 1e9
            for r in sorted([x for x in regs[:30] if isinstance(x, dict)], key=dist):
                rid = r.get("id")
                if rid is not None and rid in vistos:
                    continue
                vistos.add(rid)
                motivo = confere_registro(r, m, a, duracao, exigir_sincronizada)
                if motivo is None:
                    return r, (m, a), erros
                erros.append("ID %s: %s" % (rid, motivo))
    return None, None, erros


_STOP = {
    "pt": "que de não nao eu você voce meu minha pra para com uma um é e o a os as no na se te me mais quando sem ela ele "
          "isso tudo vai sou tem está esta amor coração coracao".split(),
    "en": "the you i and to me my it is in that of your on for love be all we don't dont can no what so baby oh "
          "just like know when this".split(),
    "es": "el la que de y no me te mi tu yo es en un una por con para lo se amor corazón como pero más".split(),
}


def idioma(texto):
    """Idioma predominante da letra (pt/en/es) para o reconhecimento de fala não chutar errado
    (Que Beleza foi transcrita como inglês e só 4 de 18 linhas foram reconhecidas)."""
    pal = norm(texto).split()
    if len(pal) < 8:
        return None
    cont = {k: sum(1 for p in pal if p in set(norm(" ".join(v)).split())) for k, v in _STOP.items()}
    melhor = max(cont, key=cont.get)
    return melhor if cont[melhor] >= max(3, 0.05 * len(pal)) else None
