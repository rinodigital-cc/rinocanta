#!/usr/bin/env python3
"""RINO CANTA LAB — troca o vigia pela versão nova SEM interromper nada (20/12/2026).

Roda solto em segundo plano (o instalador 3.1.3 liga e fecha). Espera o vigia atual ficar parado entre
ciclos (sem nenhum processo filho: render, Whisper, conferência) e só então reinicia o serviço
cc.rinocanta.vigia, que carrega o vigia.py novo. Desiste depois de 8 h. Registro em _auditoria/troca_vigia.txt.
Da v5.2 em diante isso não é mais preciso: o próprio vigia se atualiza entre ciclos.
"""
import glob, os, subprocess, sys, time

LAB = sys.argv[1]
UID = os.getuid()
fx = sorted(glob.glob(os.path.join(LAB, "dados_piloto", "faixas", "*", "")))
try:
    ALVO = [l for l in open(os.path.join(LAB, "vigia.py"), encoding="utf-8") if l.startswith("VERSAO")][0].split('"')[1].split(" estável")[0]
except Exception:
    ALVO = "vigia v5"
LOG = os.path.join(fx[0], "_auditoria", "troca_vigia.txt") if fx else os.path.join(LAB, "troca_vigia.txt")
os.makedirs(os.path.dirname(LOG), exist_ok=True)


def log(t):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (time.strftime("%d-%m %H:%M:%S"), t))


def pid_vigia():
    r = subprocess.run(["launchctl", "list", "cc.rinocanta.vigia"], capture_output=True, text=True)
    for l in r.stdout.splitlines():
        if '"PID"' in l:
            try:
                return int(l.split("=")[1].strip().rstrip(";"))
            except ValueError:
                return None
    return None


def tem_filhos(pid):
    r = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def versao_no_log():
    try:
        return open(os.path.join(LAB, "vigia.log"), encoding="utf-8", errors="replace").read()[-6000:]
    except OSError:
        return ""


log("esperando o vigia terminar o ciclo atual para carregar a versão nova (%s)" % ALVO)
fim = time.time() + 8 * 3600
livre_desde = None
while time.time() < fim:
    pid = pid_vigia()
    if pid is None:
        log("vigia não está rodando como serviço; a versão nova entra quando ele for ligado"); sys.exit(0)
    if tem_filhos(pid):
        livre_desde = None
    else:
        livre_desde = livre_desde or time.time()
        if time.time() - livre_desde >= 20:      # parado há 20 s seguidos = entre ciclos
            subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/cc.rinocanta.vigia" % UID], capture_output=True)
            for _ in range(40):
                time.sleep(3)
                if ALVO in versao_no_log():
                    log("%s ligado, sem interromper nenhuma etapa" % ALVO); sys.exit(0)
            log("reiniciei, mas o vigia não registrou a versão nova em 2 min (ver vigia_launchd.log)"); sys.exit(1)
    time.sleep(10)
log("desisti depois de 8 h esperando; a versão nova entra no próximo reinício do Mac")
