#!/usr/bin/env python3
"""RINO CANTA LAB — prepara e roda o alinhador forçado (23/12/2026). Chamado pelo vigia a cada ciclo.

1. Na primeira vez cria <LAB>/.venv-alinhar (venv separado: não mexe no motor nem no .venv-sync) e instala
   torch + torchaudio 2.2.2 (última versão com rodas para Mac Intel e Apple) e numpy<2. O modelo MMS
   (~1,2 GB) é baixado na primeira análise. Tudo registrado em <LAB>/.alinhador.json.
2. Para cada pasta/id listado em alinhar.txt (canal de atualização) ainda não analisado com a letra atual,
   roda alinhador.py e registra o resumo (o vigia grava no vigia_log).
Uso: python alinhador_lab.py --lab <LAB> --ffmpeg <ffmpeg>
"""
import argparse, glob, hashlib, json, os, platform, subprocess, sys, time

PACOTES = ["torch==2.2.2", "torchaudio==2.2.2", "numpy<2"]


def registro(lab):
    p = os.path.join(lab, ".alinhador.json")
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return {}


def gravar(lab, r):
    json.dump(r, open(os.path.join(lab, ".alinhador.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def preparar(lab, r):
    venv = os.path.join(lab, ".venv-alinhar")
    py = os.path.join(venv, "bin", "python")
    if r.get("pronto") and os.path.exists(py):
        return py
    if r.get("falhas", 0) >= 3:
        print("[alinhador] instalação falhou 3 vezes; parado (ver .alinhador.json)")
        return None
    t0 = time.time()
    info = "python %s, %s %s" % (platform.python_version(), platform.system(), platform.machine())
    print("[alinhador] instalando o alinhador (%s)..." % info)
    try:
        if not os.path.exists(py):
            subprocess.run([sys.executable, "-m", "venv", venv], check=True, capture_output=True, text=True, timeout=600)
        subprocess.run([py, "-m", "pip", "install", "-q", "--upgrade", "pip"], capture_output=True, text=True, timeout=900)
        s = subprocess.run([py, "-m", "pip", "install", "-q"] + PACOTES, capture_output=True, text=True, timeout=3000)
        if s.returncode != 0:
            raise RuntimeError((s.stdout + s.stderr)[-1500:])
        t = subprocess.run([py, "-c", "import torch, torchaudio; print(torch.__version__, torchaudio.__version__)"],
                           capture_output=True, text=True, timeout=300)
        if t.returncode != 0:
            raise RuntimeError((t.stdout + t.stderr)[-1500:])
        r.update(pronto=True, versoes=t.stdout.strip(), ambiente=info, instalado_em=time.strftime("%Y-%m-%dT%H:%M:%S"))
        gravar(lab, r)
        print("[alinhador] instalado: torch/torchaudio %s (%s, %.0f s)" % (t.stdout.strip(), info, time.time() - t0))
        return py
    except Exception as e:
        r["falhas"] = r.get("falhas", 0) + 1
        r["ultimo_erro"] = str(e)[-1500:]
        r["ambiente"] = info
        gravar(lab, r)
        print("[alinhador] instalação falhou (%d/3): %s" % (r["falhas"], str(e)[-600:]))
        return None


def listados(lab):
    out = []
    p = os.path.join(lab, "alinhar.txt")
    if os.path.exists(p):
        for l in open(p, encoding="utf-8"):
            l = l.split("#", 1)[0].strip()
            if l:
                out.append(l)
    return out


def achar_pasta(lab, item):
    base = os.path.join(lab, "dados_piloto", "faixas")
    p = os.path.join(base, item)
    if os.path.isdir(p):
        return p
    import sqlite3
    try:
        con = sqlite3.connect(os.path.join(lab, "dados_piloto", "fila.sqlite3"))
        row = con.execute("select folder from jobs where id=?", (item,)).fetchone()
        con.close()
        if row and row[0]:
            f = row[0] if os.path.isabs(row[0]) else os.path.join(base, row[0])
            if os.path.isdir(f):
                return f
    except Exception:
        pass
    return None


def assinatura(pasta):
    try:
        return hashlib.sha256(open(os.path.join(pasta, "letra.ass"), "rb").read()).hexdigest()[:16]
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", required=True)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args()
    lab = os.path.abspath(a.lab)
    try:   # 3.1.26: letra de outra versão posicionada pela voz (letra_por_voz.txt)
        import letra_por_voz
        for m in letra_por_voz.processar(lab, a.ffmpeg):
            print("[letra_por_voz] " + m, flush=True)
    except Exception as e:
        print("[letra_por_voz] erro: %r" % e, flush=True)
    itens = listados(lab)
    if not itens:
        return
    r = registro(lab)
    py = preparar(lab, r)
    if not py:
        return
    feitos = r.setdefault("feitos", {})
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alinhador.py")
    for item in itens:
        pasta = achar_pasta(lab, item)
        if not pasta:
            print("[alinhador] %s: pasta não encontrada" % item)
            continue
        sig = assinatura(pasta)
        sig = sig and sig + ":" + hashlib.sha256(open(script, "rb").read()).hexdigest()[:8]
        if not sig or feitos.get(pasta) == sig:
            continue
        s = subprocess.run([py, script, "--pasta", pasta, "--ffmpeg", a.ffmpeg], capture_output=True, text=True, timeout=3600)
        if s.returncode == 0:
            feitos[pasta] = sig
            print("[alinhador] " + s.stdout.strip()[-400:])
        else:
            r.setdefault("erros", {})[pasta] = (s.stdout + s.stderr)[-1500:]
            feitos[pasta] = sig   # não repete o erro a cada ciclo; letra nova ou correção do código reabre
            print("[alinhador] %s: erro: %s" % (os.path.basename(pasta), (s.stdout + s.stderr)[-700:]))
        gravar(lab, r)


if __name__ == "__main__":
    main()
