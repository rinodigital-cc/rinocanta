#!/usr/bin/env python3
"""RINO CANTA LAB — vigia v5 estável (19/12/2026). Substitui vigia.sh (v3/v4).

Por que Python: o vigia em bash nunca rodou etapa nenhuma (v3: carimbo com sed quebrava; v4 nunca foi
instalado) e, como LaunchAgent, o bash precisa de permissão própria do macOS para ler ~/Downloads. Este
vigia roda com o MESMO Python do painel (.venv-motor), que já tem essa permissão.

A cada ciclo (3 min), em ordem, cada etapa com tempo-limite e registro:
  0. retoma produções pausadas por falha temporária (download/letra), com intervalo crescente, até 4 vezes;
  1. refaz o padrão visual das músicas cuja identificação foi corrigida (.refazer_padrao);
  2. aplica o padrão visual aprovado aos links novos que o motor terminou (padrao_lab --novos);
  3. conferência automática total (2 validações de sync, formatos, padrão visual) -> se 100%, aprova e
     manda subir PRIVADO (conferir_lab --novos-desde);
  4. ajuste automático de sync das reprovadas só por sync (ajustar_sync --auto);
  5. troca da versão antiga no YouTube só nas músicas liberadas pelo o titular do canal (substituir --auto);
  6. aviso no Mac (notificar);
  7. telemetria: <1ª faixa>/_auditoria/estado_lab.txt, estado_lab.json (tela "Ao vivo" do painel) e vigia_log.txt.
v5.7: etapa "alinhador" (alinhador_lab.py): alinhamento forçado da letra na voz para as pastas de alinhar.txt.
v5.6: reconferir.txt (pelo canal de atualização): manda de volta para a conferência, uma vez, as pastas listadas.
v5.5: a cada ciclo corrige fichas mal identificadas ("Artista - Música (Ao Vivo)", artista vazio) pelo LRCLIB
      com a duração do áudio, e retoma produções paradas nas artes por falta de título/artista.
v5.4: código novo do motor (rino_comum, letras, piloto...) é carregado reiniciando o serviço do LAB
      só quando nenhuma produção ou tarefa está rodando (nunca corta render).
v5.3: depois do ajuste fino, a autocorreção (auto_sync.py) troca sozinha a letra das reprovadas por sincronia;
      e o LAB se atualiza sozinho pelo GitHub (rinodigital-cc/rinocanta, pasta lab/; autorizado pelo o titular do canal em
      20/12 02:28 UTC): baixa, confere o sha256, guarda cópia, roda os testes e volta à versão anterior se falhar.
v5.2: marca a etapa que está rodando (com horário de início) antes de começar, e se atualiza sozinho
entre ciclos quando vigia.py é trocado (sai e o launchd liga a versão nova), sem interromper etapa nenhuma.
Uma instância só (trava em .vigia.lock). Uso: python vigia.py --lab <LAB> [--uma-vez]
"""
import argparse, fcntl, glob, json, os, shutil, sqlite3, subprocess, sys, threading, time, traceback, urllib.request

VERSAO = "vigia v5.7 estável 23/12/2026 (alinhador forçado + autocorreção da sincronia + atualização automática + recarga do motor + identificação + reconferência)"
CICLO = 180
ATUALIZACAO_URL = "https://raw.githubusercontent.com/rinodigital-cc/rinocanta/main/lab/"
RETOMAVEIS = ("Não foi possível obter áudio", "Nenhuma letra compatível", "Download não gerou",
              "Faltam título, artista", "Execução anterior interrompida",
              "título e artista precisam estar identificados", "variante ROCK ainda não confirmada")
ESPERAS_MIN = (5, 20, 60, 180)


def agora():
    return time.strftime("%d-%m %H:%M:%S")


class Vigia:
    def __init__(self, lab):
        self.lab = lab
        self.py = self._exe(".venv-motor/bin/python", sys.executable)
        self.pubpy = self._exe("publicador_youtube/.venv/bin/python", self.py)
        self.ff = self._exe("bin/ffmpeg", "ffmpeg")
        self.logp = os.path.join(lab, "vigia.log")
        marca = os.path.join(lab, ".conferencia_desde")
        if not os.path.exists(marca):
            open(marca, "w").write(str(int(time.time())))
        self.desde = open(marca).read().strip() or "1"
        self.ultimo = {}
        self.atual = None
        self.ini_ts = int(time.time())

    def _exe(self, rel, padrao):
        p = os.path.join(self.lab, rel)
        return p if os.path.exists(p) else padrao

    def log(self, texto):
        with open(self.logp, "a", encoding="utf-8") as f:
            for l in str(texto).rstrip().splitlines():
                f.write("%s %s\n" % (agora(), l))

    def etapa(self, nome, cmd, limite):
        t0 = time.time()
        self.atual = {"nome": nome, "desde": agora(), "desde_ts": int(t0)}
        try:
            self.telemetria(getattr(self, "ini_ciclo", agora()))
        except Exception:
            pass
        try:
            r = subprocess.run(cmd, cwd=self.lab, capture_output=True, text=True, timeout=limite)
            saida = (r.stdout + r.stderr).strip()
            if saida:
                self.log("[%s] %s" % (nome, saida[-4000:]))
            st = "ok" if r.returncode == 0 else "erro %d" % r.returncode
        except subprocess.TimeoutExpired:
            st = "tempo esgotado (%d s)" % limite
            self.log("[%s] %s" % (nome, st))
        except Exception as e:
            st = "falhou: %r" % e
            self.log("[%s] %s" % (nome, st))
        self.ultimo[nome] = {"quando": agora(), "status": st, "segundos": round(time.time() - t0, 1)}
        self.atual = None
        try:
            self.telemetria(getattr(self, "ini_ciclo", agora()))
        except Exception:
            self.log("[telemetria] " + traceback.format_exc()[-800:])
        return st

    # ---------------------------------------------------------------- 0. retomar
    def jobs(self):
        try:
            c = sqlite3.connect("file:%s?mode=ro" % os.path.join(self.lab, "dados_piloto", "fila.sqlite3"), uri=True, timeout=10)
            c.row_factory = sqlite3.Row
            rows = [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY rowid")]
            c.close()
            return rows
        except Exception as e:
            self.log("[fila] ilegível: %r" % e)
            return []

    MOTOR = ("rino_comum.py", "letras.py", "piloto.py", "reprocesso.py", "gestao.py", "artes.py", "ingestao.py")

    def ocupado(self):
        n = sum(1 for j in self.jobs() if j.get("status") == "running")
        try:
            c = sqlite3.connect("file:%s?mode=ro" % os.path.join(self.lab, "dados_piloto", "gestao.sqlite3"), uri=True, timeout=10)
            n += c.execute("select count(*) from tarefas where status='rodando'").fetchone()[0]
            c.close()
        except Exception:
            pass
        return n

    def recarregar_motor(self, kick=None):
        """O serviço do LAB (painel + motor) guarda os módulos na memória: código novo só vale depois de
        reiniciá-lo. Reinicia sozinho quando os arquivos do motor mudaram E nada está rodando."""
        reg_p = os.path.join(self.lab, ".motor_carregado.json")
        atual = {}
        for n in self.MOTOR:
            for c in glob.glob(os.path.join(self.lab, n)) + glob.glob(os.path.join(self.lab, "*", n)):
                if "backup" not in c and ".venv" not in c and os.path.isfile(c):
                    atual[os.path.relpath(c, self.lab)] = int(os.path.getmtime(c))
        try:
            antes = json.load(open(reg_p))
        except Exception:
            antes = {}   # 1ª vez: não se sabe o que o serviço carregou -> reinicia uma vez, quando nada rodar
        if antes == atual:
            return "sem mudança"
        if self.ocupado():
            self.log("[recarregar_motor] código do motor mudou; aguardando nada rodando para reiniciar")
            return "aguardando"
        kick = kick or (lambda: subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/cc.rinocanta.lab.8768" % os.getuid()],
                                               capture_output=True, timeout=60))
        kick()
        ok = False
        for _ in range(45):
            time.sleep(2)
            try:
                with urllib.request.urlopen("http://127.0.0.1:8768/gestao/api/estado", timeout=10) as r:
                    ok = r.status == 200
                if ok:
                    break
            except Exception:
                pass
        json.dump(atual, open(reg_p, "w"))
        self.log("[recarregar_motor] serviço do LAB reiniciado com o código novo (%s)" % ("respondendo" if ok else "SEM RESPOSTA"))
        return "reiniciado"

    def reconferir(self):
        """reconferir.txt: pastas (ou ids da fila) para conferir de novo com as regras atuais, uma vez cada."""
        lista = os.path.join(self.lab, "reconferir.txt")
        if not os.path.exists(lista):
            return
        feitos_p = os.path.join(self.lab, ".reconferidos.json")
        feitos = json.load(open(feitos_p)) if os.path.exists(feitos_p) else {}
        pedidos = [w for l in open(lista).read().splitlines() for w in l.split("#")[0].split()]
        pastas = {os.path.basename(j.get("folder") or ""): j.get("folder") for j in self.jobs()}
        ids = {j["id"]: j.get("folder") for j in self.jobs()}
        for w in pedidos:
            if w in feitos:
                continue
            pasta = pastas.get(w) or ids.get(w) or os.path.join(self.lab, "dados_piloto", "faixas", w)
            cj = os.path.join(pasta or "", "conferencia.json")
            if os.path.exists(cj):
                os.replace(cj, cj + ".antes-reconferir-" + time.strftime("%Y%m%d-%H%M%S"))
                self.log("[reconferir] %s volta para a conferência" % os.path.basename(pasta))
            feitos[w] = agora()
        json.dump(feitos, open(feitos_p, "w"), ensure_ascii=False)

    def identificar(self):
        script = os.path.join(self.lab, "corrigir_identificacao.py")
        if not os.path.exists(script):
            return
        ffp = os.path.join(self.lab, "bin", "ffprobe")
        r = subprocess.run([self.py, script, "--lab", self.lab, "--ffprobe", ffp if os.path.exists(ffp) else "ffprobe"],
                           cwd=self.lab, capture_output=True, text=True, timeout=900)
        for l in (r.stdout or "").splitlines():
            if l.startswith("CORRIGE"):
                self.log("[identificar] " + l[:300])
        if r.returncode:
            self.log("[identificar] erro: " + (r.stderr or "")[-500:])

    def retomar(self):
        reg_p = os.path.join(self.lab, ".retomadas.json")
        reg = json.load(open(reg_p)) if os.path.exists(reg_p) else {}
        nao_p = os.path.join(self.lab, ".nao_retomar")
        nao = set(open(nao_p).read().split()) if os.path.exists(nao_p) else set()
        lib_p = os.path.join(self.lab, "retomar_liberado.txt")   # liberadas pelo titular (canal de atualização)
        if os.path.exists(lib_p):
            nao -= set(w for l in open(lib_p).read().splitlines() for w in l.split("#")[0].split())
        for j in self.jobs():
            if j.get("status") != "paused" or not j.get("automatic"):
                continue
            pasta = os.path.basename(j.get("folder") or "")
            if j["id"] in nao or pasta in nao or not any(x in (j.get("error") or "") for x in RETOMAVEIS):
                continue
            r = reg.get(j["id"], {"vezes": 0, "ultima": 0})
            if r["vezes"] >= len(ESPERAS_MIN) or time.time() - r["ultima"] < 60 * ESPERAS_MIN[r["vezes"]]:
                continue
            try:
                req = urllib.request.Request("http://127.0.0.1:8768/api/resume", data=json.dumps({"id": j["id"]}).encode(),
                                             method="POST", headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    resp.read()
                r = {"vezes": r["vezes"] + 1, "ultima": time.time()}
                reg[j["id"]] = r
                self.log("[retomar] %s (%s) tentativa %d: %s" % (pasta, j["id"][:8], r["vezes"], (j.get("error") or "")[:120]))
            except Exception as e:
                self.log("[retomar] %s: painel não aceitou (%r)" % (pasta, e))
        json.dump(reg, open(reg_p, "w"))

    # ---------------------------------------------------------------- 1. refazer padrão
    def refazer(self):
        p = os.path.join(self.lab, ".refazer_padrao")
        if not os.path.exists(p):
            return
        pastas = [l.strip() for l in open(p) if l.strip()]
        resto = []
        for pasta in pastas:
            if not os.path.isdir(pasta):
                continue
            st = self.etapa("refazer_padrao", [self.py, os.path.join(self.lab, "padrao_lab.py"), "--lab", self.lab,
                                               "--ffmpeg", self.ff, "--pasta", pasta], 3 * 3600)
            if st != "ok":
                resto.append(pasta)
        open(p, "w").write("".join(x + "\n" for x in resto))

    # ---------------------------------------------------------------- 7. telemetria
    # ---------------------------------------------------------------- atualização automática
    def atualizar(self):
        """manifest.json = {"versao": "3.1.5", "arquivos": {"nome.py": "<sha256>"}, "depois": ["painel"], "notas": ""}.
        No máximo a cada 15 min. Só nomes simples (.py/.js/.json/.txt); sha256 conferido; cópia do que existe;
        testes_estavel.py tem de passar, senão tudo volta como estava e essa versão não é tentada de novo."""
        agora_ts = time.time()
        if agora_ts - getattr(self, "_ult_atualizacao", 0) < 900:
            return
        self._ult_atualizacao = agora_ts
        import hashlib, re as _re, shutil
        reg_p = os.path.join(self.lab, "versao_lab.json")
        try:
            reg = json.load(open(reg_p, encoding="utf-8"))
        except Exception:
            reg = {}
        try:
            with urllib.request.urlopen(ATUALIZACAO_URL + "manifest.json?t=%d" % int(agora_ts), timeout=20) as r:
                man = json.loads(r.read(200000).decode("utf-8"))
        except Exception:
            return
        ver = str(man.get("versao") or "")
        chave = lambda v: [int(x) if x.isdigit() else 0 for x in _re.split(r"[.-]", v)]
        if not ver or chave(ver) <= chave(str(reg.get("versao") or "0")) or ver in reg.get("falhas", []):
            return
        arqs = man.get("arquivos") or {}
        if not arqs or any(not _re.fullmatch(r"[A-Za-z0-9_]+[.](py|js|json|txt)", n) for n in arqs):
            self.log("[atualizar] manifest %s recusado (nome de arquivo inválido)" % ver); return
        stage = os.path.join(self.lab, ".atualizacao", ver)
        os.makedirs(stage, exist_ok=True)
        try:
            for n, sha in arqs.items():
                with urllib.request.urlopen(ATUALIZACAO_URL + n + "?t=%d" % int(agora_ts), timeout=60) as r:
                    dado = r.read(5_000_000)
                if hashlib.sha256(dado).hexdigest() != sha:
                    raise ValueError("sha256 diferente em %s" % n)
                open(os.path.join(stage, n), "wb").write(dado)
        except Exception as e:
            self.log("[atualizar] download da %s falhou: %s (tento de novo depois)" % (ver, e)); return
        bk = os.path.join(self.lab, "backup_lab", "auto-%s-%s" % (ver, time.strftime("%Y%m%d-%H%M%S")))
        os.makedirs(bk, exist_ok=True)
        novos = [n for n in arqs if not os.path.exists(os.path.join(self.lab, n))]
        for n in arqs:
            if n not in novos:
                shutil.copy2(os.path.join(self.lab, n), bk)
        def desfazer():
            for n in arqs:
                if n in novos:
                    if os.path.exists(os.path.join(self.lab, n)):
                        os.remove(os.path.join(self.lab, n))
                else:
                    shutil.copy2(os.path.join(bk, n), os.path.join(self.lab, n))
        try:
            for n in arqs:
                shutil.copy2(os.path.join(stage, n), os.path.join(self.lab, n + ".novo"))
                os.replace(os.path.join(self.lab, n + ".novo"), os.path.join(self.lab, n))
            t = subprocess.run([self.py, "-W", "ignore", os.path.join(self.lab, "testes_estavel.py")], cwd=self.lab,
                               capture_output=True, text=True, timeout=900)
            if t.returncode:
                raise RuntimeError("testes falharam: " + (t.stdout + t.stderr).strip()[-600:])
            if "painel" in (man.get("depois") or []):
                p = subprocess.run([self.py, os.path.join(self.lab, "patch_painel_simples.py"), "--lab", self.lab],
                                   cwd=self.lab, capture_output=True, text=True, timeout=120)
                if p.returncode:
                    raise RuntimeError("tela do painel: " + (p.stdout + p.stderr).strip()[-300:])
        except Exception as e:
            desfazer()
            if "painel" in (man.get("depois") or []):
                subprocess.run([self.py, os.path.join(self.lab, "patch_painel_simples.py"), "--lab", self.lab],
                               cwd=self.lab, capture_output=True, timeout=120)
            reg.setdefault("falhas", []).append(ver)
            json.dump(reg, open(reg_p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            self.log("[atualizar] %s NÃO instalada; versão anterior mantida: %s" % (ver, str(e)[:800])); return
        reg.update(versao=ver, instalada_em=agora(), backup=bk, notas=man.get("notas", ""))
        reg.setdefault("historico", []).append({"versao": ver, "quando": agora(), "notas": man.get("notas", "")})
        json.dump(reg, open(reg_p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        self.log("[atualizar] versão %s instalada e testada: %s" % (ver, man.get("notas", "")))

    def copiar_fontes(self):
        """24/12: cópia do código do motor V3.1 em <1ª faixa>/_auditoria/fonte/ (o painel só serve arquivos das
        faixas), para diagnosticar falhas do motor sem pedir nada ao titular."""
        d = self.pasta_auditoria()
        if not d:
            return
        dst = os.path.join(d, "fonte")
        os.makedirs(dst, exist_ok=True)
        for p in glob.glob(os.path.join(self.lab, "motor_v31", "**", "*.py"), recursive=True)[:80]:
            rel = os.path.relpath(p, self.lab).replace(os.sep, "__")
            alvo = os.path.join(dst, rel + ".txt")
            if not os.path.exists(alvo) or os.path.getmtime(alvo) < os.path.getmtime(p):
                shutil.copy2(p, alvo)

    def pasta_auditoria(self):
        fx = sorted(glob.glob(os.path.join(self.lab, "dados_piloto", "faixas", "*", "")))
        if not fx:
            return None
        d = os.path.join(fx[0], "_auditoria")
        os.makedirs(d, exist_ok=True)
        return d

    def telemetria(self, inicio_ciclo):
        d = self.pasta_auditoria()
        if not d:
            return
        linhas = ["== RINO CANTA LAB — estado (%s) ==" % agora(), VERSAO, "pid %d, ciclo iniciado %s" % (os.getpid(), inicio_ciclo)]
        try:
            sys.path.insert(0, self.lab)
            import runtime_js
            linhas.append("runtime JS do yt-dlp: %s" % (runtime_js.achar(),))
        except Exception as e:
            linhas.append("runtime JS: erro %r" % e)
        linhas.append("etapas: " + json.dumps(self.ultimo, ensure_ascii=False))
        linhas.append("-- fila --")
        for j in self.jobs():
            linhas.append("%s %-12s %-8s etapa=%s auto=%s dl=%s %s" % (j["id"][:8], os.path.basename(j.get("folder") or ""),
                          j.get("status"), j.get("step"), j.get("automatic"), j.get("download_ok"), (j.get("error") or "")[:160]))
        pub = os.path.join(self.lab, "publicador_youtube", "estado", "publicacao.sqlite3")
        if os.path.exists(pub):
            try:
                c = sqlite3.connect("file:%s?mode=ro" % pub, uri=True, timeout=10)
                c.row_factory = sqlite3.Row
                cols = [r[1] for r in c.execute("PRAGMA table_info(uploads)")]
                keep = [x for x in cols if any(k in x.lower() for k in ("job", "tipo", "kind", "status", "video", "privacy", "visib", "erro", "error", "atualiz", "updated", "titulo", "title"))]
                linhas.append("-- publicador (últimos envios) --")
                for r in c.execute("SELECT * FROM uploads ORDER BY rowid DESC LIMIT 12"):
                    linhas.append(" | ".join("%s=%s" % (k, str(r[k])[:70]) for k in keep))
                c.close()
            except Exception as e:
                linhas.append("publicador ilegível: %r" % e)
        for j in self.jobs():
            if j.get("status") in ("queued", "running", "paused", "review") and j.get("folder"):
                for nome in ("piloto.log", "ingestao.log", "reprocesso.log"):
                    p = os.path.join(j["folder"], nome)
                    if os.path.exists(p):
                        cauda = open(p, encoding="utf-8", errors="replace").read().splitlines()[-6:]
                        linhas.append("-- %s/%s --" % (os.path.basename(j["folder"]), nome))
                        linhas += [x[:220] for x in cauda]
        linhas.insert(4, "agora: " + (json.dumps(self.atual, ensure_ascii=False) if self.atual else "esperando o próximo ciclo"))
        open(os.path.join(d, "estado_lab.txt"), "w", encoding="utf-8").write("\n".join(linhas) + "\n")
        try:
            lab_ver = json.load(open(os.path.join(self.lab, "versao_lab.json"), encoding="utf-8")).get("versao")
        except Exception:
            lab_ver = None
        dado = {"versao": VERSAO, "lab_versao": lab_ver, "pid": os.getpid(), "pulso": agora(), "pulso_ts": int(time.time()),
                "ciclo_inicio": inicio_ciclo, "intervalo_s": CICLO, "atual": self.atual, "ultimas": self.ultimo}
        tmp = os.path.join(d, ".estado_lab.json.tmp")
        open(tmp, "w", encoding="utf-8").write(json.dumps(dado, ensure_ascii=False))
        os.replace(tmp, os.path.join(d, "estado_lab.json"))
        try:
            cauda = open(self.logp, encoding="utf-8", errors="replace").read().splitlines()[-400:]
            open(os.path.join(d, "vigia_log.txt"), "w", encoding="utf-8").write("\n".join(cauda) + "\n")
        except OSError:
            pass

    # ---------------------------------------------------------------- ciclo
    def ciclo(self):
        ini = agora()
        self.ini_ciclo = ini
        self.ultimo["ciclo"] = {"quando": ini, "status": "em andamento", "segundos": 0}
        try:
            self.telemetria(ini)
        except Exception:
            self.log("[telemetria] " + traceback.format_exc()[-800:])
        L, F = self.lab, self.ff
        for nome, fn in (("atualizar", self.atualizar), ("recarregar_motor", self.recarregar_motor),
                         ("identificar", self.identificar), ("reconferir", self.reconferir),
                         ("retomar", self.retomar), ("refazer", self.refazer), ("copiar_fontes", self.copiar_fontes)):
            try:
                fn()
            except Exception:
                self.log("[%s] %s" % (nome, traceback.format_exc()[-1500:]))
        self.etapa("padrao", [self.py, os.path.join(L, "padrao_lab.py"), "--lab", L, "--ffmpeg", F, "--novos"], 3 * 3600)
        self.etapa("conferir", [self.py, os.path.join(L, "conferir_lab.py"), "--lab", L, "--ffmpeg", F,
                                "--novos-desde", self.desde], 12 * 3600)
        self.etapa("ajustar_sync", [self.py, os.path.join(L, "ajustar_sync.py"), "--lab", L, "--ffmpeg", F, "--auto"], 3 * 3600)
        if os.path.exists(os.path.join(L, "alinhador_lab.py")):
            self.etapa("alinhador", [self.py, os.path.join(L, "alinhador_lab.py"), "--lab", L, "--ffmpeg", F], 2 * 3600)
        if os.path.exists(os.path.join(L, "auto_sync.py")):
            self.etapa("auto_sync", [self.py, os.path.join(L, "auto_sync.py"), "--lab", L, "--ffmpeg", F], 2 * 3600)
        self.etapa("substituir", [self.pubpy, os.path.join(L, "substituir.py"), "--lab", L, "--auto"], 1800)
        self.etapa("notificar", [self.py, os.path.join(L, "notificar.py"), "--lab", L], 300)
        try:
            self.telemetria(ini)
        except Exception:
            self.log("[telemetria] " + traceback.format_exc()[-1500:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--uma-vez", action="store_true")
    a = ap.parse_args()
    lab = os.path.abspath(a.lab)
    trava = open(os.path.join(lab, ".vigia.lock"), "w")
    try:
        fcntl.flock(trava, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("outro vigia já está rodando", flush=True)
        return 0
    v = Vigia(lab)
    v.log("%s ligado (python %s)" % (VERSAO, sys.executable))

    def pulso():
        # telemetria a cada 3 min mesmo durante etapas longas (render/Whisper)
        while True:
            time.sleep(CICLO)
            try:
                v.telemetria(getattr(v, "ini_ciclo", agora()))
            except Exception:
                pass
    if not a.uma_vez:
        threading.Thread(target=pulso, daemon=True).start()
    arquivo = os.path.abspath(__file__)
    versao_arquivo = os.path.getmtime(arquivo)
    while True:
        try:
            v.ciclo()
        except Exception:
            v.log("[ciclo] " + traceback.format_exc()[-2000:])
        if a.uma_vez:
            return 0
        try:
            if os.path.getmtime(arquivo) != versao_arquivo:
                v.log("vigia.py foi atualizado: reiniciando entre ciclos para carregar a versão nova")
                return 0
        except OSError:
            pass
        time.sleep(CICLO)


if __name__ == "__main__":
    sys.exit(main())
