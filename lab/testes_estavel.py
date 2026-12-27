#!/usr/bin/env python3
"""Testes da versão estável (rodam no container do Claude e no Mac, pelo instalador).
Sem rede: as respostas do LRCLIB são as reais de 19/12 (resumidas). Uso: python testes_estavel.py"""
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest, wave

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import rino_comum as C  # noqa: E402
import letras  # noqa: E402
AQUI_T = os.path.dirname(os.path.abspath(__file__))
import validar_sync_asr as V  # noqa: E402

LRC = "[00:10.00] primeira linha da musica\n[00:15.50] segunda linha da musica\n[00:21.00] terceira linha\n"


def reg(i, t, a, d, lrc=LRC, alb="X"):
    return {"id": i, "trackName": t, "artistName": a, "albumName": alb, "duration": d, "instrumental": False,
            "syncedLyrics": lrc, "plainLyrics": "x"}


# Respostas do LRCLIB vistas no Mac em 19/12 (search), resumidas
BASE = {
    ("Fullgás", "Marina Lima"): [reg(1, "Fullgás", "Marina Lima", 248, alb="Fullgás"), reg(2, "Fullgas", "Marina Lima", 244)],
    ("Take Yo' Praise", "Camille Yarbrough"): [reg(3, "Take Yo' Praise", "Camille Yarbrough", 254, alb="Mellow Days"),
                                               reg(4, "Take Yo' Praise", "Camille Yarbrough", 254, lrc="", alb="Iron Pot")],
    ("I Am A Cliché", "X-Ray Spex"): [reg(5, "I Am a Cliché", "X‐Ray Spex", 116, alb="Live 2008"),
                                      reg(6, "I Am A Cliche", "X-Ray Spex", 108)],
    ("Killing In The Name", "Rage Against The Machine"): [reg(7, "Killing In The Name", "Rage Against The Machine", 313)],
}


class FakeFetch:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        from urllib.parse import urlparse, parse_qs
        self.urls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        hits = [r for (t, a), rs in BASE.items() for r in rs
                if C.norm(t) == C.norm(q.get("track_name")) and C.norm(a) == C.norm(q.get("artist_name"))]
        if "/api/get" in url:
            raise OSError("HTTP Error 404: Not Found")   # comportamento real visto no Mac
        return hits


class Identificacao(unittest.TestCase):
    def test_limpar(self):
        self.assertEqual(C.limpar_titulo("Take Yo’ Praise (1975)"), "Take Yo' Praise")
        self.assertEqual(C.limpar_titulo("Killing In The Name (Legendado em Português)"), "Killing In The Name")
        self.assertEqual(C.limpar_titulo("Marina Lima (1984)"), "Marina Lima")
        self.assertEqual(C.limpar_titulo("Creep - Official Music Video"), "Creep")
        self.assertEqual(C.limpar_titulo("Shitlist [HD]"), "Shitlist")
        self.assertEqual(C.limpar_titulo("Que Beleza"), "Que Beleza")
        self.assertEqual(C.limpar_titulo("Love Letter"), "Love Letter")   # não confunde "Letter" com "letra"

    def test_separar(self):
        self.assertIn(("Love Letter", "Clairy Browne & the Bangin' Rackettes"),
                      C.separar('Clairy Browne & the Bangin\' Rackettes "Love Letter"'))
        self.assertEqual(C.separar("L7 - Shitlist (Official Video)")[0], ("Shitlist", "L7"))
        self.assertEqual(C.separar("Sem separador"), [])

    def test_trocados(self):
        r, par, _ = C.buscar_lrclib("Marina Lima (1984)", "Fullgás", 247.6, fetch=FakeFetch())
        self.assertEqual(par, ("Fullgás", "Marina Lima")); self.assertEqual(r["id"], 1)

    def test_ano_e_apostrofo(self):
        r, par, _ = C.buscar_lrclib("Take Yo’ Praise (1975)", "Camille Yarbrough", 253.2, fetch=FakeFetch())
        self.assertEqual((r["id"], par[0]), (3, "Take Yo' Praise"))

    def test_hifen_unicode_e_duracao(self):
        r, _, _ = C.buscar_lrclib("I Am A Cliché", "X-Ray Spex", 115.0, fetch=FakeFetch())
        self.assertEqual(r["id"], 5)                          # 116 s casa; 108 s (outra gravação) não
        r, _, erros = C.buscar_lrclib("I Am A Cliché", "X-Ray Spex", 130.0, fetch=FakeFetch())
        self.assertIsNone(r); self.assertTrue(any("duração" in e for e in erros))

    def test_titulo_do_youtube(self):
        r, par, _ = C.buscar_lrclib("", "", 254.0, "Camille Yarbrough - Take Yo' Praise (1975)", fetch=FakeFetch())
        self.assertEqual(par, ("Take Yo' Praise", "Camille Yarbrough"))

    def test_artista_errado_recusado(self):
        self.assertIsNotNone(C.confere_registro(reg(9, "Fullgás", "Outro Artista", 248), "Fullgás", "Marina Lima", 248))

    def test_idioma(self):
        self.assertEqual(C.idioma("Que beleza é sentir a natureza, ter certeza pra onde vai e de onde vem, que beleza é saber seu nome"), "pt")
        self.assertEqual(C.idioma("I think you're hot, I think you're cute, you know what's good for you and me baby"), "en")


class Letras(unittest.TestCase):
    def pasta(self, musica, artista, dur):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "ficha.csv"), "w", encoding="utf-8") as f:
            f.write("fonte,id,musica,artista,album,pendencias\nx,y,%s,%s,Alb,nada\n" % (musica, artista))
        with wave.open(os.path.join(d, "instrumental.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(1000); w.writeframes(b"\0\0" * int(dur * 1000))
        json.dump({"id": "y", "title": "", "duration": dur}, open(os.path.join(d, "metadados_origem.json"), "w"))
        return d

    def setUp(self):
        self.flag = os.path.join(AQUI, "letras_lrclib_autorizado")
        self.criou = not os.path.exists(self.flag)
        if self.criou:
            open(self.flag, "w").close()

    def tearDown(self):
        if self.criou:
            os.remove(self.flag)

    def test_acquire_corrige_ficha(self):
        d = self.pasta("Marina Lima (1984)", "Fullgás", 247.0)
        self.assertTrue(letras.acquire(d, fetch=FakeFetch()))
        _, row = letras.ler_ficha(d)
        self.assertEqual((row["musica"], row["artista"]), ("Fullgás", "Marina Lima"))
        self.assertIn("[00:10.00] primeira", open(os.path.join(d, "letra.lrc")).read())
        prov = json.load(open(os.path.join(d, "letra_origem.json")))
        self.assertTrue(prov["ficha_corrigida"]); self.assertEqual(prov["record_id"], 1)
        self.assertTrue(any(n.startswith("ficha.csv.antes-identificacao") for n in os.listdir(d)))
        self.assertFalse(letras.acquire(d, fetch=FakeFetch()))           # idempotente: já tem letra
        shutil.rmtree(d)

    def test_acquire_sem_letra_preserva(self):
        d = self.pasta("Musica Inexistente", "Ninguem", 200.0)
        with self.assertRaises(RuntimeError):
            letras.acquire(d, fetch=FakeFetch())
        self.assertFalse(os.path.exists(os.path.join(d, "letra.lrc")))
        _, row = letras.ler_ficha(d)
        self.assertEqual(row["musica"], "Musica Inexistente")
        shutil.rmtree(d)

    def test_convert_igual_ao_original(self):
        out, added, _ = letras.convert(LRC, 30.0)
        self.assertTrue(added); self.assertTrue(out.endswith("[00:30.00]\n"))
        with self.assertRaises(ValueError):
            letras.convert("[00:40.00] além do fim", 30.0)


def ass_de(linhas):
    """letra.ass mínimo: [(inicio, [palavras], duração_por_palavra)]"""
    out = ["[Events]"]
    for ini, ws, dp in linhas:
        h, r = divmod(ini, 3600); m, s = divmod(r, 60)
        corpo = "".join("{\\kf%d}%s " % (int(dp * 100), w) for w in ws)
        out.append("Dialogue: 0,%d:%02d:%05.2f,%d:%02d:%05.2f,Default,,0,0,0,,%s" % (h, m, s, h, m, s + 5, corpo))
    return "\n".join(out) + "\n"


class Sync(unittest.TestCase):
    def caso(self, desloc_por_linha, atraso=0.4, faltando=0.2, troca=None):
        import random
        random.seed(1)
        linhas = [(10 + 6 * i, ["palavra%d" % i, "cantando%d" % i, "verso%d" % i, "final%d" % i], 0.4) for i in range(20)]
        d = tempfile.mkdtemp()
        open(os.path.join(d, "letra.ass"), "w").write(ass_de(linhas))
        ouv = []
        for i, (ini, ws, dp) in enumerate(linhas):
            for k, w in enumerate(ws):
                if random.random() < faltando:
                    continue
                t = ini + k * dp + atraso + desloc_por_linha(i) + random.uniform(-0.25, 0.25)
                ouv.append((t, t + 0.3, (" " + w) if troca is None else troca(w)))
        return V.avaliar(V.linhas_ass(os.path.join(d, "letra.ass")), ouv)

    def test_sync_certa_aprova(self):
        r = self.caso(lambda i: 0.0)
        self.assertEqual(r["status"], "aprovada", r); self.assertAlmostEqual(r["atraso_whisper_s"], 0.4, delta=0.2)

    def test_trecho_deslocado_reprova(self):
        r = self.caso(lambda i: 2.5 if 6 <= i <= 11 else 0.0)
        self.assertEqual(r["status"], "reprovada", r); self.assertTrue(r["fora"])

    def test_letra_inteira_deslocada_reprova(self):
        r = self.caso(lambda i: 3.0, atraso=0.0)
        self.assertEqual(r["status"], "reprovada", r)

    def test_voz_inaudivel_inconclusiva(self):
        r = self.caso(lambda i: 0.0, faltando=0.97)
        self.assertEqual(r["status"], "inconclusiva", r)

    def test_grafia_aproximada(self):
        r = self.caso(lambda i: 0.0, troca=lambda w: w.upper() + ",")
        self.assertEqual(r["status"], "aprovada", r)


class Ingestao(unittest.TestCase):
    def test_runtime_e_retentativa(self):
        import runtime_js
        d = tempfile.mkdtemp()
        script = os.path.join(d, "falso.py")
        cont = os.path.join(d, "n")
        open(script, "w").write("import sys,os\np=%r\nn=int(open(p).read()) if os.path.exists(p) else 0\nopen(p,'w').write(str(n+1))\n"
                                "print('HTTP Error 429: Too Many Requests' if n==0 else 'ok')\nsys.exit(1 if n==0 else 0)\n" % cont)
        with open(os.path.join(d, "log"), "a+", encoding="utf-8") as log:
            runtime_js.baixar([sys.executable, script], log, tentativas=2, espera=0)
        self.assertEqual(open(cont).read(), "2")
        self.assertIsInstance(runtime_js.args(), list)

    def test_erro_definitivo_nao_repete(self):
        import runtime_js
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "log"), "a+", encoding="utf-8") as log:
            with self.assertRaises(subprocess.CalledProcessError):
                runtime_js.baixar([sys.executable, "-c", "print('Video unavailable');import sys;sys.exit(1)"], log, tentativas=3, espera=0)

    def test_ingestao_tem_correcoes(self):
        s = open(os.path.join(AQUI, "ingestao.py"), encoding="utf-8").read()
        self.assertIn("*runtime_js.args()", s); self.assertIn("runtime_js.baixar(cmd,log)", s)
        self.assertIn("'--no-cookies'", s)   # continua sem cookies


class SyncV3(unittest.TestCase):
    """Bateria de erros de propósito (19/12, dados reais do Mac): a v3 tem de pegar linha trocada e não pode
    aprovar música com poucas linhas ouvidas."""
    def musica(self, perda=0.25, seed=1):
        import random
        rnd = random.Random(seed)
        voc = ("love night fire heart dream baby dance tonight forever shadow river golden broken wonder city lights "
               "running burning falling calling sister thunder silver window highway morning").split()
        refrao = [rnd.choice(voc) for _ in range(6)]
        linhas, t = [], 10.0
        for i in range(36):
            ws = refrao if i % 6 == 5 else [rnd.choice(voc) for _ in range(rnd.randint(4, 8))]
            tt, lw = t, []
            for w in ws:
                lw.append((w, round(tt, 2))); tt += rnd.uniform(0.25, 0.5)
            linhas.append((lw[0][1], " ".join(ws), lw)); t = tt + rnd.uniform(0.8, 3.0)
        pal = [(tw - 0.4 + rnd.gauss(0, 0.15), tw + 0.3, " " + w) for _, _, lw in linhas for w, tw in lw if rnd.random() >= perda]
        return linhas, pal

    def test_bateria_completa(self):
        linhas, pal = self.musica()
        res = V.bateria(linhas, pal)
        self.assertEqual(len(res), 15)
        self.assertEqual([r for r in res if not r["acertou"]], [])

    def test_linha_trocada_reprova(self):
        linhas, pal = self.musica()
        self.assertEqual(V.avaliar(V.mutar(linhas, "trecho_trocado"), pal)["status"], "reprovada")

    def test_pouco_ouvida_vira_conferencia_no_ouvido(self):
        linhas, pal = self.musica(perda=0.7)
        r = V.avaliar(linhas, pal)
        self.assertEqual(r["status"], "inconclusiva", r); self.assertIn("ouvido", r["motivo"])


class PainelSimples(unittest.TestCase):
    def test_patch_idempotente_e_reversivel(self):
        import patch_painel_simples as P
        d = tempfile.mkdtemp()
        src = 'HTML = """<html><body><script>function renderNova(){}</script></body></html>"""\n'
        open(os.path.join(d, "gestao.py"), "w").write(src)
        self.assertEqual(P.aplicar(d), 0); self.assertEqual(P.aplicar(d), 0)
        t = open(os.path.join(d, "gestao.py")).read()
        self.assertEqual(t.count("RINO-SIMPLES-INICIO"), 1); self.assertIn("RINO-SIMPLES-v2", t); self.assertIn("Ao vivo", t)
        ns = {}; exec(compile(t, "gestao.py", "exec"), ns)
        self.assertIn("Cole o link", ns["HTML"])
        self.assertEqual(P.aplicar(d, desfazer=True), 0)
        self.assertEqual(open(os.path.join(d, "gestao.py")).read(), src)

    def test_chaves_dobradas(self):
        import patch_painel_simples as P
        d = tempfile.mkdtemp()
        src = 'def pagina():\n    return f"""<html><body><script>function renderNova(){{}} h(\'div\',{{x:1}})</script></body></html>"""\n'
        open(os.path.join(d, "gestao.py"), "w").write(src)
        self.assertEqual(P.aplicar(d), 0)
        ns = {}; exec(compile(open(os.path.join(d, "gestao.py")).read(), "g", "exec"), ns)
        self.assertIn("function el(tag, attrs, kids){", ns["pagina"]())

    def test_js_sem_caracteres_perigosos(self):
        js = open(os.path.join(AQUI, "painel_simples.js"), encoding="utf-8").read()
        for c in ("\\", "%", '"""', "$", "`"):
            self.assertNotIn(c, js)


class Vigia52(unittest.TestCase):
    def test_etapa_atual_e_json(self):
        import importlib, vigia as VG
        importlib.reload(VG)
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "dados_piloto", "faixas", "AAA"))
        v = VG.Vigia(d)
        v.jobs = lambda: []
        vistos = []
        orig = v.telemetria
        def tel(ini):
            orig(ini)
            vistos.append(json.load(open(os.path.join(d, "dados_piloto", "faixas", "AAA", "_auditoria", "estado_lab.json"))))
        v.telemetria = tel
        st = v.etapa("conferir", [sys.executable, "-c", "print(1)"], 30)
        self.assertEqual(st, "ok")
        self.assertEqual(vistos[0]["atual"]["nome"], "conferir")          # marcada ANTES de rodar
        self.assertIsNone(vistos[-1]["atual"]); self.assertEqual(vistos[-1]["ultimas"]["conferir"]["status"], "ok")
        self.assertIn("v5.7", vistos[-1]["versao"])

    def test_se_atualiza_entre_ciclos(self):
        src = open(os.path.join(AQUI, "vigia.py"), encoding="utf-8").read()
        self.assertIn("os.path.getmtime(arquivo) != versao_arquivo", src)


class AutoSync(unittest.TestCase):
    PAL = ["night", "falls", "over", "the", "city", "lights", "burn", "bright", "tonight", "again",
           "running", "faster", "through", "empty", "streets", "calling", "out", "your", "name", "loud"]

    def _letra(self, desloc=0.0, n=14):
        linhas, pal = [], []
        for i in range(n):
            t = 12 + 6.0 * i
            ws = [self.PAL[(i * 3 + k) % len(self.PAL)] for k in range(5)]
            linhas.append("[%02d:%05.2f] %s" % (int((t + desloc) // 60), (t + desloc) % 60, " ".join(ws)))
            pal += [(round(t + 0.42 * k, 2), round(t + 0.42 * k + 0.35, 2), " " + w) for k, w in enumerate(ws)]
        return "\n".join(linhas) + "\n", pal

    def test_combinar_escutas(self):
        import conferir_lab as CL
        ap, rp, ic = {"status": "aprovada"}, {"status": "reprovada", "erros_grosseiros": 2}, {"status": "inconclusiva", "erros_grosseiros": 0}
        self.assertEqual(CL.combinar_escutas(ap, None, False)["status"], "aprovada")
        self.assertEqual(CL.combinar_escutas(ic, ap, False)["status"], "aprovada")
        self.assertEqual(CL.combinar_escutas(rp, ap, True)["status"], "reprovada")      # prova forte não some
        self.assertEqual(CL.combinar_escutas(ic, ic, True)["status"], "aprovada")       # voz gritada + 1ª validação OK
        self.assertEqual(CL.combinar_escutas(ic, ic, False)["status"], "inconclusiva")
        self.assertEqual(CL.combinar_escutas(ic, dict(ic, erros_grosseiros=1), True)["status"], "reprovada")

    def test_testar_certa_e_errada(self):
        import numpy as np, auto_sync as AS
        certa, pal = self._letra()
        errada, _ = self._letra(2.5)
        ons = np.array([12 + 6.0 * i for i in range(14)])
        self.assertTrue(AS.testar(certa, 120, [pal], ons)["ok"])
        self.assertFalse(AS.testar(errada, 120, [pal], ons)["ok"])

    def test_troca_sozinha_e_nao_repete(self):
        import numpy as np, auto_sync as AS, wave
        d = tempfile.mkdtemp()
        certa, pal = self._letra()
        errada, _ = self._letra(2.5)
        with wave.open(os.path.join(d, "instrumental.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\0\0" * 8000 * 120)
        open(os.path.join(d, "ficha.csv"), "w").write("musica,artista\nNight Song,The Band\n")
        open(os.path.join(d, "letra.lrc"), "w").write(errada)
        json.dump({"palavras": [list(p) for p in pal]}, open(os.path.join(d, "sync_asr.json"), "w"))
        json.dump({"ok": False, "job": "J1", "sincronizacao": {"ok": False}, "ajuste_tentado": "x"}, open(os.path.join(d, "conferencia.json"), "w"))
        reg = {"id": 77, "trackName": "Night Song", "artistName": "The Band", "duration": 120, "syncedLyrics": certa}
        aplicadas = []
        orig_on, orig_ap = AS.onsets, AS.aplicar
        AS.onsets = lambda pasta, ff: np.array([12 + 6.0 * i for i in range(14)])
        AS.aplicar = lambda job, lrc: aplicadas.append((job, lrc)) or {}
        try:
            msg = AS.corrigir(d, d, "ffmpeg", fetch=lambda url: [reg])
            self.assertIn("LRCLIB 77", msg); self.assertEqual(len(aplicadas), 1); self.assertEqual(aplicadas[0][0], "J1")
            # o motor aplicou a letra, mas a conferência completa reprovou de novo: não pode aplicar a mesma outra vez
            open(os.path.join(d, "letra.lrc"), "w").write(aplicadas[0][1])
            time.sleep(0.01)
            json.dump({"ok": False, "job": "J1", "sincronizacao": {"ok": False}, "ajuste_tentado": "x"}, open(os.path.join(d, "conferencia.json"), "w"))
            msg2 = AS.corrigir(d, d, "ffmpeg", fetch=lambda url: [reg])
            self.assertEqual(len(aplicadas), 1, msg2); self.assertIn("nenhuma", msg2)
        finally:
            AS.onsets, AS.aplicar = orig_on, orig_ap


class Atualizador(unittest.TestCase):
    def _servidor(self, arquivos):
        import http.server, threading
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                n = self.path.split("?")[0].rsplit("/", 1)[-1]
                if n in arquivos:
                    b = arquivos[n]; self.send_response(200); self.end_headers(); self.wfile.write(b)
                else:
                    self.send_response(404); self.end_headers()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d/lab/" % srv.server_port

    def _lab(self, teste_passa=True):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "dados_piloto", "faixas", "AAA"))
        open(os.path.join(d, "modulo.py"), "w").write("X = 1\n")
        open(os.path.join(d, "testes_estavel.py"), "w").write("import sys, os\nsys.exit(0 if %r else 1)\n" % teste_passa)
        return d

    def _rodar(self, d, url):
        import importlib, vigia as VG
        importlib.reload(VG)
        VG.ATUALIZACAO_URL = url
        v = VG.Vigia(d); v.atualizar()
        return v

    def _man(self, ver, arqs):
        import hashlib
        return json.dumps({"versao": ver, "arquivos": {n: hashlib.sha256(b).hexdigest() for n, b in arqs.items()}, "notas": "t"}).encode()

    def test_instala_com_testes_ok(self):
        d = self._lab(); novo = {"modulo.py": b"X = 2\n", "novo.py": b"Y = 1\n"}
        url = self._servidor(dict(novo, **{"manifest.json": self._man("9.0.1", novo)}))
        self._rodar(d, url)
        self.assertEqual(open(os.path.join(d, "modulo.py")).read(), "X = 2\n")
        self.assertEqual(json.load(open(os.path.join(d, "versao_lab.json")))["versao"], "9.0.1")

    def test_testes_falham_volta_tudo(self):
        d = self._lab(teste_passa=False); novo = {"modulo.py": b"X = 3\n", "novo.py": b"Y = 1\n"}
        url = self._servidor(dict(novo, **{"manifest.json": self._man("9.0.2", novo)}))
        self._rodar(d, url)
        self.assertEqual(open(os.path.join(d, "modulo.py")).read(), "X = 1\n")
        self.assertFalse(os.path.exists(os.path.join(d, "novo.py")))
        self.assertIn("9.0.2", json.load(open(os.path.join(d, "versao_lab.json")))["falhas"])

    def test_sha_errado_e_nome_perigoso_recusados(self):
        d = self._lab(); novo = {"modulo.py": b"X = 4\n"}
        man = json.loads(self._man("9.0.3", novo)); man["arquivos"]["modulo.py"] = "0" * 64
        url = self._servidor(dict(novo, **{"manifest.json": json.dumps(man).encode()}))
        self._rodar(d, url)
        self.assertEqual(open(os.path.join(d, "modulo.py")).read(), "X = 1\n")
        d2 = self._lab(); man2 = {"versao": "9.0.4", "arquivos": {"../fora.py": "0" * 64}}
        url2 = self._servidor({"manifest.json": json.dumps(man2).encode()})
        self._rodar(d2, url2)
        self.assertFalse(os.path.exists(os.path.join(d2, "versao_lab.json")))

    def test_versao_igual_ou_antiga_nao_reinstala(self):
        d = self._lab(); json.dump({"versao": "9.1.0"}, open(os.path.join(d, "versao_lab.json"), "w"))
        novo = {"modulo.py": b"X = 5\n"}
        url = self._servidor(dict(novo, **{"manifest.json": self._man("9.0.9", novo)}))
        self._rodar(d, url)
        self.assertEqual(open(os.path.join(d, "modulo.py")).read(), "X = 1\n")


class Politica(unittest.TestCase):
    def test_conferencia_antiga_usa_sync_asr(self):
        import politica_catalogo as PC
        d = tempfile.mkdtemp()
        json.dump({"ok": True, "resumo": "ok"}, open(os.path.join(d, "conferencia.json"), "w"))
        json.dump({"status": "aprovada"}, open(os.path.join(d, "sync_asr.json"), "w"))
        self.assertEqual(PC.qualidade(d)[0], "aprovada")
        json.dump({"status": "reprovada"}, open(os.path.join(d, "sync_asr.json"), "w"))
        self.assertEqual(PC.qualidade(d)[0], "reprovada")


class EnvioAuto(unittest.TestCase):
    """20/12: música corrigida tem de sair sozinha: política lê a conferência NOVA e o motor fica approved."""
    def test_grava_antes_do_envio_e_libera_motor(self):
        import sqlite3
        import conferir_lab as C
        lab = tempfile.mkdtemp()
        pasta = os.path.join(lab, "dados", "jobs", "faixa")
        os.makedirs(pasta)
        db = os.path.join(lab, "dados", "fila.sqlite3")
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE jobs (id TEXT, start REAL, mode TEXT, approved INTEGER)")
        c.execute("INSERT INTO jobs VALUES ('j1', 1, 'real', 0)")
        c.execute("INSERT INTO jobs VALUES ('j2', 1, 'real', 0)")
        c.commit(); c.close()
        json.dump({"ok": False, "resumo": "velha reprovada"}, open(os.path.join(pasta, "conferencia.json"), "w"))
        visto = {}
        orig = {k: getattr(C, k) for k in ("ficha", "conferir_sync", "validar_asr", "conferir_arquivos",
                                           "job_da_pasta", "qa_atual", "avisar_painel", "envio_automatico")}
        try:
            C.ficha = lambda p: ("M", "A")
            C.conferir_sync = lambda p, f: {"ok": True, "fora": []}
            C.validar_asr = lambda p, f, ok=False: {"status": "aprovada"}
            C.conferir_arquivos = lambda p, k, f: {"ok": True, "problemas": []}
            C.job_da_pasta = lambda p: "j1"
            C.qa_atual = lambda j: {}
            C.avisar_painel = lambda j, ok, m: "ok"
            def espia(p, j, out):
                visto["disco_ok"] = json.load(open(os.path.join(p, "conferencia.json")))["ok"]
                return "espia"
            C.envio_automatico = espia
            out = C.conferir(pasta, "", "ffmpeg")
        finally:
            for k, v in orig.items():
                setattr(C, k, v)
        self.assertTrue(visto["disco_ok"])
        self.assertEqual(json.load(open(os.path.join(pasta, "conferencia.json")))["envio_automatico"], "espia")
        self.assertIn("approved=1", C.liberar_no_motor(pasta, "j1"))
        c = sqlite3.connect(db)
        self.assertEqual(dict(c.execute("SELECT id, approved FROM jobs")), {"j1": 1, "j2": 0})
        c.close()


ARTES_FALSO = """import csv, sys
from pathlib import Path

def make_pop(folder,engine,row):
    return 'POP'

def make_rock(folder,engine):
    with (Path(folder)/'ficha.csv').open(encoding='utf-8-sig',newline='') as f: row=next(csv.DictReader(f))
    genre=(row.get('genero') or '').casefold()
    if not ('rock' in genre or 'punk' in genre):
        raise RuntimeError('Artes: variante ROCK ainda não confirmada para esta faixa')
    return 'ROCK'

def make(folder,engine):
    with (Path(folder)/'ficha.csv').open(encoding='utf-8-sig',newline='') as f: row=next(csv.DictReader(f))
    vid=(row.get('id') or '').strip(); artist=(row.get('artista') or '').strip().casefold(); title=(row.get('musica') or '').strip().casefold()
    genre=(row.get('genero') or '').strip().casefold()
    if genre in ('pop','dance'):
        return make_pop(folder,engine,row)
    return make_rock(folder,engine)

if __name__=='__main__':
    print(make(sys.argv[1],sys.argv[2]))
"""


class ArtesGenero(unittest.TestCase):
    """20/12: The Hunger travou nas artes por gênero vazio na ficha."""
    def _montar(self, tags):
        import importlib.util, io, urllib.request, patch_artes
        d = tempfile.mkdtemp()
        a = os.path.join(d, "artes.py")
        open(a, "w", encoding="utf-8").write(ARTES_FALSO)
        self.assertEqual(patch_artes.aplicar(a), "aplicado")
        self.assertEqual(patch_artes.aplicar(a), "já estava")
        f = os.path.join(d, "faixa"); os.makedirs(f)
        open(os.path.join(f, "ficha.csv"), "wb").write(
            "fonte,id,musica,artista,genero,pendencias\r\nx,abc,The Hunger,The Distillers,,\"a, b\"\r\n".encode("utf-8-sig"))
        spec = importlib.util.spec_from_file_location("artes_t", a)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        corpo = json.dumps({"artists": [{"name": "The Distillers", "score": 100,
                                          "tags": [{"name": t, "count": 5} for t in (tags or [])]}]}).encode()
        orig = urllib.request.urlopen
        class R(io.BytesIO):
            def __enter__(s): return s
            def __exit__(s, *x): return False
        def falso(req, timeout=0):
            if tags is None:
                raise OSError("sem rede")
            return R(corpo)
        urllib.request.urlopen = falso
        try:
            res = m.make(f, "motor")
        finally:
            urllib.request.urlopen = orig
        with open(os.path.join(f, "ficha.csv"), encoding="utf-8-sig", newline="") as h:
            import csv as _c
            linha = next(_c.DictReader(h))
        return res, linha

    def test_punk_vira_rock(self):
        res, linha = self._montar(["punk", "punk rock", "rock"])
        self.assertEqual(res, "ROCK"); self.assertEqual(linha["genero"], "punk rock")
        self.assertEqual(linha["pendencias"], "a, b"); self.assertEqual(linha["musica"], "The Hunger")

    def test_pop_e_sem_rede(self):
        self.assertEqual(self._montar(["pop", "dance"])[0], "POP")
        res, linha = self._montar(None)
        self.assertEqual(res, "POP"); self.assertEqual(linha["genero"], "")


class AutoIncluir(unittest.TestCase):
    def test_lista_do_canal_de_atualizacao(self):
        import conferir_lab as C
        d = tempfile.mkdtemp()
        open(os.path.join(d, ".auto_incluir"), "w").write("a\nb\n")
        open(os.path.join(d, "auto_incluir.txt"), "w").write("# comentario\nc\n")
        self.assertEqual(C.auto_incluidas(d), {"a", "b", "c"})


class AoVivo(unittest.TestCase):
    """20/12: Chico Chico - Blues da Piedade (Ao Vivo) parou sem letra."""
    def test_titulo_ao_vivo_e_artista_vazio(self):
        import rino_comum as R, urllib.error
        recs = [{"id": 1, "trackName": "Blues da Piedade (Ao Vivo)", "artistName": "Chico Chico", "duration": 271,
                 "syncedLyrics": "[00:29.25] x"}]
        def fetch(u):
            if "/get?" in u:
                raise urllib.error.HTTPError(u, 404, "Not Found", None, None)
            return recs if ("Piedade" in u and "Chico" in u) else []
        r, par, _ = R.buscar_lrclib("Chico Chico - Blues da Piedade (Ao Vivo)", "", 271, "", fetch=fetch)
        self.assertEqual((r or {}).get("id"), 1)
        self.assertEqual(par, ("Blues da Piedade", "Chico Chico"))
        self.assertIsNone(R.buscar_lrclib("Blues da Piedade", "Cazuza", 271, "", fetch=fetch)[0])
        self.assertIsNone(R.buscar_lrclib("Chico Chico - Blues da Piedade (Ao Vivo)", "", 200, "", fetch=fetch)[0])


class RecargaMotor(unittest.TestCase):
    def test_so_reinicia_quando_mudou_e_livre(self):
        import vigia as V
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "dados_piloto"))
        open(os.path.join(d, "rino_comum.py"), "w").write("x=1\n")
        v = V.Vigia(d) if hasattr(V, "Vigia") else None
        if v is None:
            self.skipTest("classe do vigia com outro nome")
        v.log = lambda m: None
        v.jobs = lambda: []
        chamadas = []
        dormir = V.time.sleep
        V.time.sleep = (lambda s: None)
        self.addCleanup(setattr, V.time, "sleep", dormir)
        self.assertEqual(v.recarregar_motor(kick=lambda: chamadas.append(1)), "reiniciado")   # 1ª vez
        chamadas.clear()
        self.assertEqual(v.recarregar_motor(kick=lambda: chamadas.append(1)), "sem mudança")
        os.utime(os.path.join(d, "rino_comum.py"), (time.time() + 100, time.time() + 100))
        v.jobs = lambda: [{"status": "running"}]
        self.assertEqual(v.recarregar_motor(kick=lambda: chamadas.append(1)), "aguardando")
        self.assertEqual(chamadas, [])
        v.jobs = lambda: []
        self.assertEqual(v.recarregar_motor(kick=lambda: chamadas.append(1)), "reiniciado")
        self.assertEqual(chamadas, [1])
        self.assertEqual(v.recarregar_motor(kick=lambda: chamadas.append(1)), "sem mudança")


class DataDoLink(unittest.TestCase):
    """20/12: jobs.start é o trecho do Short (segundos), não a data do link."""
    def test_usa_arquivos_da_pasta(self):
        import conferir_lab as C
        d = tempfile.mkdtemp()
        open(os.path.join(d, "ficha.csv"), "w").write("x")
        open(os.path.join(d, "metadados_origem.json"), "w").write("{}")
        os.utime(os.path.join(d, "metadados_origem.json"), (1000, 1000))
        self.assertEqual(C.job_inicio(d, "qualquer"), 1000)
        self.assertGreater(C.criada_em(tempfile.mkdtemp()), 1e9)


class Reconferir(unittest.TestCase):
    def test_uma_vez_por_pasta(self):
        import vigia as V
        d = tempfile.mkdtemp()
        f = os.path.join(d, "dados_piloto", "faixas", "ABC"); os.makedirs(f)
        open(os.path.join(f, "conferencia.json"), "w").write("{}")
        open(os.path.join(d, "reconferir.txt"), "w").write("# comentario\nABC\n")
        v = V.Vigia(d); v.log = lambda m: None; v.jobs = lambda: [{"id": "j1", "folder": f}]
        v.reconferir()
        self.assertFalse(os.path.exists(os.path.join(f, "conferencia.json")))
        open(os.path.join(f, "conferencia.json"), "w").write("{}")
        v.reconferir()
        self.assertTrue(os.path.exists(os.path.join(f, "conferencia.json")))


class Liberadas(unittest.TestCase):
    def test_liberado_sai_do_bloqueio(self):
        import conferir_lab as C
        d = tempfile.mkdtemp()
        open(os.path.join(d, ".nao_retomar"), "w").write("a\nb\n")
        open(os.path.join(d, "retomar_liberado.txt"), "w").write("# titular liberou\nb\n")
        self.assertEqual(C.nao_retomar(d), {"a"})


class PelaVoz(unittest.TestCase):
    def test_reposiciona_linhas_atrasadas(self):
        import auto_sync as A
        versos = ["one two three four five", "six seven eight nine ten", "eleven twelve thirteen fourteen",
                  "red green blue yellow black", "north south east west up", "cat dog bird fish horse",
                  "apple banana cherry grape lemon", "monday tuesday wednesday thursday"]
        lrc = "".join("[00:%05.2f] %s\n" % (10 + 6 * i, v) for i, v in enumerate(versos))
        pal = []
        for i, v in enumerate(versos):
            t0 = 10 + 6 * i + (1.5 if i >= 3 else 0.0)   # da 4ª linha em diante a voz entra 1,5 s depois
            ws = v.split()
            for k, w in enumerate(ws):
                pal.append((t0 + 0.4 * k, t0 + 0.4 * k + 0.3, w))
        novo = A.pela_voz(lrc, 70, pal)
        self.assertIsNotNone(novo)
        ts = [float(x[4:9]) for x in novo.splitlines() if x.strip().endswith(tuple(v.split()[-1] for v in versos))]
        self.assertAlmostEqual(ts[0], 10.0, delta=0.6)
        self.assertAlmostEqual(ts[5], 10 + 30 + 1.5, delta=0.6)


class RegrasNovas(unittest.TestCase):
    def test_reanalisa_quem_foi_analisada_sem_pela_voz(self):
        import auto_sync as A, tempfile, time
        d = tempfile.mkdtemp()
        open(os.path.join(d, "letra.ass"), "w").write("x")
        json.dump({"ok": False, "ajuste_tentado": True, "sincronizacao": {"ok": True},
                   "sincronizacao_asr": {"status": "reprovada"}}, open(os.path.join(d, "conferencia.json"), "w"))
        time.sleep(0.05)
        json.dump({"trocas": 0, "testadas": {}}, open(os.path.join(d, "auto_sync.json"), "w"))
        self.assertTrue(A.precisa(d))
        json.dump({"trocas": 0, "testadas": {}, "regras": A.REGRAS}, open(os.path.join(d, "auto_sync.json"), "w"))
        self.assertFalse(A.precisa(d))


class Alinhador(unittest.TestCase):
    def test_letra_no_alfabeto_do_modelo(self):
        import alinhador as A
        self.assertEqual(A.norm("Fullgás!"), "fullgas")
        self.assertEqual(A.norm("I'll"), "i'll")
        self.assertEqual(A.norm("T.K.O"), "tko")

    def test_le_inicio_da_primeira_palavra_do_ass(self):
        import alinhador as A
        d = tempfile.mkdtemp()
        p = os.path.join(d, "letra.ass")
        open(p, "w", encoding="utf-8").write(
            "Dialogue: 0,0:00:10.00,0:00:14.00,K,,0,0,0,,{\\k50}{\\kf40}Want {\\kf30}more\n")
        ls = A.linhas_ass(p)
        self.assertEqual(len(ls), 1)
        self.assertAlmostEqual(ls[0][0], 10.5, places=2)
        self.assertEqual(ls[0][2], ["want", "more"])

    def test_lista_e_registro(self):
        import alinhador_lab as AL
        lab = tempfile.mkdtemp()
        os.makedirs(os.path.join(lab, "dados_piloto", "faixas", "abc"))
        open(os.path.join(lab, "alinhar.txt"), "w").write("# comentario\nabc  # TKO\n")
        self.assertEqual(AL.listados(lab), ["abc"])
        self.assertTrue(AL.achar_pasta(lab, "abc").endswith("abc"))
        self.assertIsNone(AL.achar_pasta(lab, "naoexiste"))


class FichasManuais(unittest.TestCase):
    def test_aplica_ficha_conferida(self):
        lab = tempfile.mkdtemp()
        pasta = os.path.join(lab, "dados_piloto", "faixas", "xyz")
        os.makedirs(pasta)
        open(os.path.join(pasta, "ficha.csv"), "w", encoding="utf-8").write("musica,artista,pendencias\nBabes In Toyland - Bruise Violet (Video),,\n")
        open(os.path.join(lab, "fichas.txt"), "w", encoding="utf-8").write("# x\nxyz | Bruise Violet | Babes In Toyland\n")
        r = subprocess.run([sys.executable, os.path.join(AQUI_T, "corrigir_identificacao.py"), "--lab", lab],
                           capture_output=True, text=True, timeout=120)
        self.assertIn("CORRIGE xyz", r.stdout + r.stderr)
        _, row = letras.ler_ficha(pasta)
        self.assertEqual((row["musica"], row["artista"]), ("Bruise Violet", "Babes In Toyland"))


class VozSeparada(unittest.TestCase):
    def test_reconhecimento_usa_voice_npy(self):
        import numpy as np
        d = tempfile.mkdtemp()
        t = np.arange(44100) / 44100.0
        np.save(os.path.join(d, "voice.npy"), np.asfortranarray(np.stack([np.sin(2 * np.pi * 440 * t)] * 2).astype(np.float32)))
        y = V.voz_separada(d)
        self.assertEqual(len(y), 16000)
        self.assertAlmostEqual(float(np.abs(np.fft.rfft(y)).argmax()), 440.0, delta=2)
        self.assertIsNone(V.voz_separada(tempfile.mkdtemp()))


class PeloAlinhador(unittest.TestCase):
    def test_reposiciona_pelas_linhas_do_alinhamento(self):
        import auto_sync as A
        versos = ["want more real attention", "at my expense guess you forgot", "you talk good ill eat glass",
                  "i heard you read my mind", "outside im waiting"]
        lrc = "".join("[00:%05.2f] %s\n" % (10 + 4 * i, v) for i, v in enumerate(versos)) + "[00:40.00]\n"
        al = {"linhas": [{"linha": v, "diferenca": 2.0, "confianca": 0.1} for v in versos]}
        al["linhas"][2]["diferenca"] = 9.0   # medida absurda: alisada pelos vizinhos
        novo = A.pelo_alinhador(lrc, 60, al)
        ts = [float(x[4:9]) for x in novo.splitlines() if x.strip()[10:].strip()]
        self.assertAlmostEqual(ts[0], 12.0, delta=0.05)
        self.assertAlmostEqual(ts[2], 20.0, delta=0.05)
        self.assertIsNone(A.pelo_alinhador(lrc, 60, {"linhas": []}))


class EscutaForte(unittest.TestCase):
    def test_modelo_maior_so_para_as_listadas(self):
        import conferir_lab as CL
        lab = tempfile.mkdtemp()
        open(os.path.join(lab, "escuta_forte.txt"), "w").write("# x\nabc  medium  # TKO\n")
        self.assertEqual(CL.escuta_forte(lab, os.path.join(lab, "dados_piloto", "faixas", "abc")), "medium")
        self.assertIsNone(CL.escuta_forte(lab, os.path.join(lab, "dados_piloto", "faixas", "xyz")))


class ConferenciaV32(unittest.TestCase):
    """3.1.24: palavras inventadas pelo Whisper, refrão repetido e 20 testes de sabotagem."""
    def test_tira_rajada_e_repeticao(self):
        p = [(10.0, 10.3, " some"), (11.0, 11.2, " CURRENCY"), (12.0, 12.2, " CURRENCY"), (13.0, 13.1, " CURRENCY")]
        p += [(20.0, 20.0, w) for w in ("fuck", "you", "I", "won't", "do")] + [(21.0, 21.3, " ok")]
        limpo, n = V.limpar_alucinacoes(p)
        self.assertEqual([w.strip() for _, _, w in limpo], ["some", "ok"]); self.assertEqual(n, 8)

    def test_busca_livre_nao_junta_frase_de_longe(self):
        linhas = [(100.0, "fuck you i wont do", [("fuck", 100.0), ("you", 100.3), ("i", 100.6), ("wont", 100.9), ("do", 101.2)])]
        A = [("now", 40.0), ("you", 40.3), ("fuck", 99.0), ("you", 99.3), ("i", 99.6), ("wont", 99.9), ("do", 100.2)]
        self.assertIsNone(V._busca_livre(linhas, 0, A[:2] + [("x", 99.0)] + A[3:]))

    def test_refrao_repetido_nao_desloca(self):
        ls, pal = [], []
        for i in range(28):   # versos diferentes, refrão de 12 linhas iguais (a cada 2,6 s), versos diferentes
            t = 10 + 2.6 * i
            if 8 <= i < 20:
                ws = ["now", "you", "do", "what", "they", "told", "ya"] + (["under", "control"] if i % 2 else [])
                ouv = ws[:7]   # o Whisper não ouve o "under control"
            else:
                ws = ouv = ["verso%d" % i, "cantando%d" % i, "palavra%d" % i, "final%d" % i]
            ls.append((t, " ".join(ws), [(w, t + 0.25 * k) for k, w in enumerate(ws)]))
            pal += [(t + 0.25 * k + 0.1, t + 0.25 * k + 0.3, " " + w) for k, w in enumerate(ouv)]
        r = V.avaliar_com_bateria(ls, pal)
        self.assertEqual(r["status"], "aprovada", r.get("fora")); self.assertEqual(r["bateria"]["acertos"], 20)

    def test_outra_linha_ouvida_no_lugar(self):
        ls = [(10.0, "alfa beta gama delta", [("alfa", 10.0), ("beta", 10.4), ("gama", 10.8), ("delta", 11.2)]),
              (20.0, "um dois tres quatro", [("um", 20.0), ("dois", 20.4), ("tres", 20.8), ("quatro", 21.2)])]
        A = [("um", 10.1), ("dois", 10.5), ("tres", 10.9), ("quatro", 11.3)]
        self.assertAlmostEqual(V._outra_linha_ouvida(ls, 0, A), -10.0, delta=0.01)
        self.assertIsNone(V._outra_linha_ouvida(ls, 0, [("alfa", 10.1), ("beta", 10.5), ("gama", 10.9), ("delta", 11.3)]))

    def test_metade_deslocada_reprova(self):
        ls, pal = [], []
        for i in range(14):
            t = 12 + 6.0 * i
            ws = ["palavra%d" % i, "cantando%d" % i, "verso%d" % i, "final%d" % i]
            d = 1.2 if i >= 7 else 0.0
            ls.append((t + d, " ".join(ws), [(w, t + d + 0.4 * k) for k, w in enumerate(ws)]))
            pal += [(t + 0.4 * k, t + 0.4 * k + 0.3, " " + w) for k, w in enumerate(ws)]
        self.assertEqual(V.avaliar(ls, pal)["status"], "reprovada")


class LetraPorVoz(unittest.TestCase):
    """3.1.26: letra com tempos de outra versão (mais longa) posicionada pela voz ouvida."""
    def test_versao_mais_curta(self):
        import letra_por_voz as P, random
        random.seed(3)
        lin = [(26.5 + 6.5 * i, "linha%d palavra%d cantando%d verso%d" % (i, i, i, i)) for i in range(30)]
        lrc = "\n".join("%s %s" % (P.fmt(t), x) for t, x in lin) + "\n[03:45.63]\n"
        pal = []
        for t, x in lin:
            real = t - 8.0
            if real > 200:
                continue
            for k, w in enumerate(x.split()):
                if random.random() < 0.25:
                    continue
                pal.append((real + 0.35 * k + 0.15, real + 0.35 * k + 0.4, " " + w))
        novo, info = P.posicionar(lrc, 212.3, pal)
        self.assertIsNotNone(novo, info)
        primeira = P.ler_lrc(novo)[0][0]
        self.assertAlmostEqual(primeira, 18.65, delta=0.3)
        self.assertTrue(all(t < 212.3 for t, _ in P.ler_lrc(novo)))

    def test_destrava_ass_incompleto(self):
        import letra_por_voz as P
        d = tempfile.mkdtemp()
        open(os.path.join(d, "letra.ass"), "w").write("metade")
        os.utime(os.path.join(d, "letra.ass"), (time.time() - 100, time.time() - 100))
        open(os.path.join(d, "letra.lrc"), "w").write("[00:01.00] a b c\n[00:05.00]\n")
        chamadas, item = [], {}
        self.assertTrue(P.destravar(d, "J9", item, lambda j: chamadas.append(j) or "ok"))
        self.assertEqual(chamadas, ["J9"]); self.assertFalse(os.path.exists(os.path.join(d, "letra.ass")))
        open(os.path.join(d, "letra.ass"), "w").write("de novo")
        os.utime(os.path.join(d, "letra.ass"), (time.time() - 100, time.time() - 100))
        self.assertIsNone(P.destravar(d, "J9", item, lambda j: chamadas.append(j) or "ok"))   # uma vez só

    def test_pouca_voz_nao_aplica(self):
        import letra_por_voz as P
        lrc = "\n".join("%s linha%d verso%d final%d" % (P.fmt(10 + 5 * i), i, i, i) for i in range(10)) + "\n"
        novo, info = P.posicionar(lrc, 120, [(12.0, 12.3, " linha0"), (12.4, 12.6, " verso0")])
        self.assertIsNone(novo); self.assertIn("erro", info)


class LetraEmUso(unittest.TestCase):
    def test_candidatas_partem_do_ass_e_nao_do_lrc_antigo(self):
        import auto_sync as A
        d = tempfile.mkdtemp()
        open(os.path.join(d, "letra.lrc"), "w", encoding="utf-8").write("[00:53.48] So vou te contar um segredo\n[01:00.00]\n")
        open(os.path.join(d, "letra.ass"), "w", encoding="utf-8").write(
            "Dialogue: 2,0:00:46.36,0:00:46.66,D,,0,0,0,,{\\pos(960,435)}So vou te contar\n"
            "Dialogue: 2,0:00:46.66,0:00:52.36,D,,0,0,0,,{\\pos(960,435)}{\\kf40}So {\\kf30}vou {\\kf30}te {\\kf50}contar\n")
        lrc = A.letra_em_uso(d)
        self.assertTrue(lrc.startswith("[00:46.66] So vou te contar"), lrc)
        self.assertIn("[00:52.36]", lrc)


if __name__ == "__main__":
    r = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if r.wasSuccessful() else 1)
