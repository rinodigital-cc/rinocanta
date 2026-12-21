#!/usr/bin/env python3
"""RINO CANTA LAB — 3.1.6 (20/12/2026): artes não travam mais por gênero vazio na ficha.

Causa (The Hunger, 20/12): ficha.csv sem gênero -> artes.py cai em make_rock, que recusa
("variante ROCK ainda não confirmada") porque o gênero não diz rock/punk. A produção ficava pausada.
Correção: com gênero vazio, artes.py consulta as tags do artista no MusicBrainz (gratuito, sem chave),
grava o gênero na ficha e escolhe a variante: rock/punk/metal -> ROCK; o resto -> POP/DANCE provisória.
Sem resposta do MusicBrainz -> POP/DANCE provisória (as artes finais são refeitas pelo padrão do canal).
Uso: python patch_artes.py <artes.py>   (idempotente; backup <artes.py>.antes-316)
"""
import shutil, sys, py_compile

ANCORA = "    return make_rock(folder,engine)\n"
MARCA = "# RINO-316-genero"
NOVO_FIM = """    if not genre:  # RINO-316-genero: ficha sem gênero não trava mais as artes
        genre = _genero_musicbrainz(folder)
    if genre and not any(k in genre for k in ('rock', 'punk')):
        return make_pop(folder,engine,row)
    if not genre:
        return make_pop(folder,engine,row)
    return make_rock(folder,engine)
"""
FUNCAO = '''
def _genero_musicbrainz(folder):  # RINO-316-genero
    """Gênero pelo MusicBrainz (tags do artista) e gravado na ficha.csv. '' se não achar."""
    import csv as _csv, io as _io, json as _json, urllib.parse as _up, urllib.request as _ur
    ficha = Path(folder) / 'ficha.csv'
    bruto = ficha.read_bytes()
    bom = bruto.startswith(b'\\xef\\xbb\\xbf')
    linhas = list(_csv.DictReader(_io.StringIO(bruto.decode('utf-8-sig'), newline='')))
    if not linhas:
        return ''
    artista = (linhas[0].get('artista') or '').strip()
    if not artista:
        return ''
    try:
        q = _up.urlencode({'query': 'artist:"%s"' % artista.replace('"', ''), 'fmt': 'json', 'limit': '3'})
        req = _ur.Request('https://musicbrainz.org/ws/2/artist/?' + q, headers={'User-Agent': 'RINO-CANTA-LAB/3.1.6'})
        with _ur.urlopen(req, timeout=20) as r:
            dados = _json.loads(r.read().decode('utf-8'))
    except Exception:
        return ''
    tags = []
    for a in dados.get('artists') or []:
        if (a.get('name') or '').casefold() == artista.casefold() or (a.get('score') or 0) >= 95:
            tags = [t.get('name', '').casefold() for t in sorted(a.get('tags') or [], key=lambda t: -(t.get('count') or 0))]
            break
    txt = ' | '.join(tags)
    if 'punk' in txt:
        genero = 'punk rock'
    elif any(k in txt for k in ('metal', 'grunge', 'rock', 'psychobilly', 'rockabilly')):
        genero = 'rock'
    elif any(k in txt for k in ('mpb', 'samba', 'bossa', 'brazilian')):
        genero = 'mpb'
    elif any(k in txt for k in ('pop', 'dance', 'electro', 'disco', 'synth')):
        genero = 'pop'
    elif any(k in txt for k in ('soul', 'funk', 'r&b', 'rhythm and blues', 'jazz', 'blues')):
        genero = 'soul'
    else:
        return ''
    linhas[0]['genero'] = genero
    saida = _io.StringIO()
    w = _csv.DictWriter(saida, fieldnames=list(linhas[0].keys()))
    w.writeheader(); w.writerows(linhas)
    ficha.write_bytes(saida.getvalue().encode('utf-8-sig' if bom else 'utf-8'))
    return genero

'''


def aplicar(caminho):
    src = open(caminho, encoding="utf-8").read()
    if MARCA in src:
        return "já estava"
    if src.count(ANCORA) != 1 or "\ndef make(folder,engine):" not in src or "def make_pop(" not in src:
        raise RuntimeError("artes.py diferente do esperado; nada alterado")
    novo = src.replace(ANCORA, NOVO_FIM, 1).replace("\ndef make(folder,engine):", FUNCAO + "\ndef make(folder,engine):", 1)
    shutil.copy2(caminho, caminho + ".antes-316")
    open(caminho + ".novo", "w", encoding="utf-8").write(novo)
    try:
        py_compile.compile(caminho + ".novo", doraise=True)
    except Exception:
        import os; os.remove(caminho + ".novo"); raise
    import os
    os.replace(caminho + ".novo", caminho)
    return "aplicado"


if __name__ == "__main__":
    print(aplicar(sys.argv[1]))
