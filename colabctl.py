#!/usr/bin/env python3
"""
colabctl — controla o llama-server (Qwen4) no Colab com estado e log auditáveis.

Roda na VM do Colab. Dois jeitos de invocar:

  # dentro do kernel, com histórico do colab (streaming ao vivo)
  colab exec -s qwen4 --env Q4_CMD=start --env Q4_PROFILE=128K_MAX_QUALITY -f colabctl.py

  # por SSH (shell independente do kernel; ótimo para status/stop/logs)
  colab ssh -s qwen4 -- python3 /content/colabctl.py status

Artefatos na VM:

  /content/state/status.json     último estado, legível por máquina
  /content/state/events.jsonl    auditoria append-only (um JSON por linha)
  /content/state/server.pid      PID do llama-server atual
  /content/logs/server-<ts>.log  log com timestamp em cada linha

Fonte da verdade em tempo real = processo llama-server (pgrep + /health).
O status.json é só um retrato que sempre pode ser reconstruído.
"""

import argparse
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace

BASE = os.environ.get("Q4_BASE", "/content")
STATE = os.path.join(BASE, "state")
LOGS = os.path.join(BASE, "logs")
STATUS = os.path.join(STATE, "status.json")
EVENTS = os.path.join(STATE, "events.jsonl")
PIDFILE = os.path.join(STATE, "server.pid")
STATUS_PID = os.path.join(STATE, "statusd.pid")
STATUS_PORT = int(os.environ.get("Q4_STATUS_PORT", "8099"))

LLAMA_DIR = os.path.join(BASE, "llama.cpp")
BUILD_DIR = os.path.join(LLAMA_DIR, "build")
SERVER = os.path.join(BUILD_DIR, "bin", "llama-server")

REPO = "unsloth/Qwen4-35B-A3B-GGUF"
MODEL_DIR = os.path.join(BASE, "models", "qwen4")
ALIAS = "qwen4-35b-a3b"
PORT = int(os.environ.get("Q4_PORT", "8000"))
HOST = os.environ.get("Q4_HOST", "127.0.0.1")
FORWARD_PORT = os.environ.get("Q4_FORWARD_PORT", "18000")

BUILD_CACHE = os.environ.get("Q4_BUILD_CACHE", "off").strip().lower()
BUILD_CACHE_DIR = os.environ.get(
    "Q4_BUILD_CACHE_DIR", "/content/drive/MyDrive/qwen4/llama-build")
BUILD_CACHE_META = os.path.join(BUILD_CACHE_DIR, "META.json")

# Cache do build no Hugging Face Hub (alternativa ao Drive; ver KI-04).
HF_REPO = os.environ.get("Q4_HF_REPO", "").strip()
HF_FILE = os.environ.get("Q4_HF_FILE", "llama-build.tar.gz").strip()
HF_TOKEN = (os.environ.get("Q4_HF_TOKEN")
            or os.environ.get("HF_TOKEN") or "").strip()
HF_TOKEN_FILE = os.environ.get("Q4_HF_TOKEN_FILE", "").strip()
if not HF_TOKEN and HF_TOKEN_FILE and os.path.exists(HF_TOKEN_FILE):
    try:
        with open(HF_TOKEN_FILE, encoding="utf-8") as _tok:
            HF_TOKEN = _tok.read().strip()
    except OSError:
        pass
HF_WORK = os.path.join(BASE, "hf-build")

# Motor: "prebuilt" baixa o binário do llama.cpp (sem compilar); "compile"
# compila da fonte como antes. Ver prebuilt.py.
ENGINE = os.environ.get("Q4_ENGINE", "prebuilt").strip().lower()
CUDA_RUNTIME = os.path.join(BUILD_DIR, "cuda-runtime")
DRIVER_LIB_DIRS = ("/usr/lib64-nvidia", "/usr/local/nvidia/lib64")

PROFILES = {
    "128K_MAX_QUALITY": {
        "quant": "UD-IQ4_XS",
        "ctx": 131072,
        "ngl": 38,
        "ctk": "q8_0",
        "ctv": "q4_0",
        "vram_gb": 21.9,
        "desc": "melhor qualidade em 4 bits, no limite da VRAM",
    },
    "128K_AGENT": {
        "quant": "UD-Q3_K_XL",
        "ctx": 131072,
        "ngl": 99,
        "ctk": "q8_0",
        "ctv": "q8_0",
        "vram_gb": 18.5,
        "desc": "3 bits dinâmico, tudo na GPU",
    },
    "256K_AGENT": {
        "quant": "UD-Q3_K_XL",
        "ctx": 262144,
        "ngl": 99,
        "ctk": "q8_0",
        "ctv": "q4_0",
        "vram_gb": 21.5,
        "desc": "melhor equilíbrio para repositórios grandes",
    },
    "1M_EXTREME": {
        "quant": "UD-IQ2_XXS",
        "ctx": 1048576,
        "ngl": 99,
        "ctk": "q8_0",
        "ctv": "q8_0",
        "vram_gb": 21.0,
        "desc": "contexto máximo; cache 8 bits",
    },
}
DEFAULT_PROFILE = "128K_MAX_QUALITY"


# --------------------------------------------------------------------------- #
# Estado, eventos e log
# --------------------------------------------------------------------------- #
def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_dirs():
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(LOGS, exist_ok=True)


def read_status():
    try:
        with open(STATUS, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_status(**kv):
    _ensure_dirs()
    cur = read_status()
    cur.update(kv)
    cur["updated_at"] = _stamp()
    tmp = f"{STATUS}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATUS)
    return cur


def event(phase, msg, **data):
    _ensure_dirs()
    rec = {"ts": _stamp(), "phase": phase, "msg": msg}
    if data:
        rec["data"] = data
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def say(phase, msg, **data):
    print(f"[{_stamp()}] {phase:<9} {msg}", flush=True)
    event(phase, msg, **data)


def run(cmd, phase, timeout=None):
    say(phase, f"$ {cmd}")
    p = subprocess.run(cmd, shell=True, text=True, capture_output=True, timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    if out.strip():
        print(out.strip()[-3000:], flush=True)
    if p.returncode != 0:
        event(phase, "comando falhou", rc=p.returncode, cmd=cmd, tail=out[-800:])
        raise RuntimeError(f"falhou (rc={p.returncode}): {cmd}")
    return out


# --------------------------------------------------------------------------- #
# Inspeção do hardware e do processo
# --------------------------------------------------------------------------- #
def gpu_info():
    out = subprocess.run(
        "nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free,"
        "compute_cap,driver_version --format=csv,noheader",
        shell=True, text=True, capture_output=True,
    ).stdout.strip()
    if not out:
        return {}
    name, total, used, free, cc, driver = [x.strip() for x in out.split(",")]
    return {"name": name, "total": total, "used": used, "free": free,
            "cc": cc, "driver": driver}


def vram_used_gb():
    out = subprocess.run(
        "nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits",
        shell=True, text=True, capture_output=True,
    ).stdout.strip()
    try:
        return round(int(out.split()[0]) / 1024, 1)
    except Exception:
        return None


def http(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read(2000).decode("utf-8", "replace")
    except Exception as e:
        return None, str(e)


def health_ok():
    code, body = http(f"http://127.0.0.1:{PORT}/health")
    return code == 200 and "ok" in body


def cmdline_args(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read().split(b"\0")
        return [x.decode("utf-8", "replace") for x in raw if x]
    except Exception:
        return []


def _arg_value(args, flag):
    try:
        return args[args.index(flag) + 1]
    except (ValueError, IndexError):
        return None


def find_servers():
    out = subprocess.run("pgrep -af llama-server || true", shell=True,
                         text=True, capture_output=True).stdout
    found = []
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2 or "llama-server" not in parts[1]:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        args = cmdline_args(pid)
        found.append({
            "pid": pid,
            "args": args,
            "ctx": _arg_value(args, "-c"),
            "ngl": _arg_value(args, "-ngl"),
            "model": _arg_value(args, "-m"),
            "alias": _arg_value(args, "--alias"),
            "host": _arg_value(args, "--host"),
            "port": _arg_value(args, "--port"),
        })
    return found


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def pid_running(pid):
    """Vivo e não-zumbi."""
    try:
        with open(f"/proc/{int(pid)}/stat", "r") as f:
            return f.read().split()[2] != "Z"
    except Exception:
        return False


def pid_uptime(pid):
    out = subprocess.run(f"ps -o etimes= -p {pid}", shell=True,
                         text=True, capture_output=True).stdout.strip()
    try:
        s = int(out)
    except ValueError:
        return None
    return f"{s // 60}m{s % 60}s" if s >= 60 else f"{s}s"


def detect_profile(ctx, model):
    ctx = str(ctx or "")
    model = (model or "").lower()
    for name, p in PROFILES.items():
        if str(p["ctx"]) == ctx and p["quant"].lower() in model:
            return name
    for name, p in PROFILES.items():
        if str(p["ctx"]) == ctx:
            return name
    return None


def live_server():
    for s in find_servers():
        if health_ok():
            s["healthy"] = True
            s["profile"] = detect_profile(s.get("ctx"), s.get("model"))
            return s
    servers = find_servers()
    if servers:
        servers[0]["healthy"] = False
        servers[0]["profile"] = detect_profile(servers[0].get("ctx"), servers[0].get("model"))
        return servers[0]
    return None


# --------------------------------------------------------------------------- #
# Download com progresso auditável
# --------------------------------------------------------------------------- #
def dir_bytes(path):
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def expected_total(quant):
    try:
        from huggingface_hub import HfApi
        info = HfApi().model_info(REPO, files_metadata=True)
        total = 0
        for sib in info.siblings:
            name = sib.rfilename
            if name.lower().endswith(".gguf") and quant.lower() in name.lower() \
                    and "mmproj" not in name.lower():
                total += (sib.size or 0)
        return total
    except Exception as e:
        event("download", "não consegui obter tamanho total", error=str(e))
        return 0


class Progress(threading.Thread):
    def __init__(self, total, phase):
        super().__init__(daemon=True)
        self.total = total
        self.phase = phase
        self.stop = False

    def run(self):
        while not self.stop:
            b = dir_bytes(MODEL_DIR)
            if self.total:
                pct = 100.0 * b / self.total
                write_status(phase=self.phase,
                             progress={"bytes": b, "total": self.total, "pct": round(pct, 1)})
                say(self.phase, f"{b/1e9:.2f}/{self.total/1e9:.2f} GB ({pct:.0f}%)",
                    bytes=b, total=self.total)
            else:
                write_status(phase=self.phase, progress={"bytes": b, "total": 0, "pct": None})
                say(self.phase, f"baixado {b/1e9:.2f} GB (total desconhecido)", bytes=b)
            for _ in range(10):
                if self.stop:
                    return
                time.sleep(1)


def acha_gguf(quant):
    arquivos = sorted(glob.glob(os.path.join(MODEL_DIR, "**", "*.gguf"), recursive=True))
    cand = [f for f in arquivos
            if quant.lower() in f.lower() and "mmproj" not in os.path.basename(f).lower()]
    if not cand:
        raise RuntimeError(f"nenhum GGUF com '{quant}' em {MODEL_DIR}")
    primeiros = [f for f in cand if "00001-of-" in os.path.basename(f)]
    if primeiros:
        return primeiros[0], cand
    unicos = [f for f in cand if "-of-" not in os.path.basename(f)]
    return (unicos or cand)[0], cand


def download_model(profile):
    quant = profile["quant"]
    say("download", f"quantização {quant} do {REPO}")
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "1")
    try:
        import huggingface_hub  # noqa: F401
    except ImportError:
        run("pip install -q -U huggingface_hub hf_transfer", "download")
    from huggingface_hub import snapshot_download

    os.makedirs(MODEL_DIR, exist_ok=True)
    total = expected_total(quant)
    prog = Progress(total, "download")
    prog.start()
    try:
        snapshot_download(repo_id=REPO, allow_patterns=[f"*{quant}*.gguf"],
                          local_dir=MODEL_DIR)
    finally:
        prog.stop = True
        prog.join(timeout=3)

    model, shards = acha_gguf(quant)
    gb = sum(os.path.getsize(f) for f in shards) / 1e9
    say("download", f"pronto: {len(shards)} shard(s), {gb:.2f} GB")
    write_status(download={"model": model, "shards": len(shards), "gb": round(gb, 2)})
    return model


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #
def _cuda_version():
    try:
        out = subprocess.run("nvcc --version", shell=True, text=True,
                             capture_output=True, timeout=20).stdout
    except Exception:
        return "unknown"
    for tok in out.replace(",", " ").split():
        t = tok.lstrip("Vv")
        if t[:1].isdigit() and "." in t:
            return t
    return "unknown"


def drive_ready():
    return os.path.isdir("/content/drive/MyDrive")


def _bin_dir():
    return os.path.join(BUILD_DIR, "bin")


def _cache_bin():
    return os.path.join(BUILD_CACHE_DIR, "bin")


def _fix_exec(bindir):
    for name in ("llama-server", "llama-cli"):
        p = os.path.join(bindir, name)
        if os.path.exists(p):
            os.chmod(p, os.stat(p).st_mode | 0o111)


def _validate_server(server):
    if not os.path.exists(server):
        return False
    p = subprocess.run(["ldd", server], text=True, capture_output=True)
    if "not found" in ((p.stdout or "") + (p.stderr or "")):
        return False
    try:
        r = subprocess.run([server, "--help"], capture_output=True, text=True,
                           timeout=30)
        return r.returncode in (0, 1)
    except Exception:
        return False


def hf_ready():
    return bool(HF_REPO and HF_TOKEN)


def _hf_check():
    if not HF_REPO:
        say("build", "Q4_HF_REPO não definido; cache HF ignorado")
        return False
    if not HF_TOKEN:
        say("build", "Q4_HF_TOKEN/HF_TOKEN ausente; cache HF ignorado")
        return False
    return True


def _hf_lib():
    try:
        import huggingface_hub as hh
    except ImportError:
        say("build", "instalando huggingface_hub...")
        run(f"{sys.executable} -m pip install -q huggingface_hub", "build")
        import huggingface_hub as hh
    return hh


def _tar_dir_to(src, tar):
    work = os.path.dirname(tar)
    os.makedirs(work, exist_ok=True)
    stage = tar + ".d"
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage, exist_ok=True)
    run(f"cp -rL {src}/. {stage}/", "build")
    run(f"chmod -R a+rX {stage}", "build")
    _fix_exec(stage)
    run(f"tar -C {stage} -czf {tar} .", "build")
    shutil.rmtree(stage, ignore_errors=True)
    return tar


def _untar_to(tar, dest):
    os.makedirs(dest, exist_ok=True)
    run(f"tar -C {dest} -xzf {tar}", "build")
    run(f"chmod -R a+rX {dest}", "build")
    _fix_exec(dest)


def _save_hf():
    src = _bin_dir()
    if not os.path.exists(os.path.join(src, "llama-server")):
        say("build", "sem binário local para cachear")
        return False
    if not _hf_check():
        return False
    try:
        hh = _hf_lib()
        hh.create_repo(HF_REPO, repo_type="model", token=HF_TOKEN,
                       exist_ok=True, private=True)
        tar = _tar_dir_to(src, os.path.join(HF_WORK, HF_FILE))
        meta = {"cuda": _cuda_version(), "arch": "89", "date": _stamp(),
                "file": HF_FILE}
        metap = os.path.join(HF_WORK, "META.json")
        with open(metap, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)
        api = hh.HfApi()
        mb = os.path.getsize(tar) / 1e6
        say("build", f"enviando build para HF {HF_REPO}/{HF_FILE} (~{mb:.0f} MB)")
        api.upload_file(path_or_fileobj=tar, path_in_repo=HF_FILE,
                        repo_id=HF_REPO, repo_type="model", token=HF_TOKEN)
        api.upload_file(path_or_fileobj=metap, path_in_repo="META.json",
                        repo_id=HF_REPO, repo_type="model", token=HF_TOKEN)
        say("build", f"build cacheado no HF (CUDA {meta['cuda']})")
        write_status(build_cache={"transport": "hf", "repo": HF_REPO,
                                  "file": HF_FILE, "cuda": meta["cuda"],
                                  "cached": True})
        return True
    except Exception as e:
        say("build", f"falha ao enviar para o HF ({e})")
        return False


def _restore_hf(dest=None):
    if not _hf_check():
        return False
    dst = dest or _bin_dir()
    try:
        hh = _hf_lib()
        say("build", f"baixando build de HF {HF_REPO}/{HF_FILE}")
        meta = {}
        try:
            mp = hh.hf_hub_download(repo_id=HF_REPO, filename="META.json",
                                    repo_type="model", token=HF_TOKEN)
            meta = json.load(open(mp, encoding="utf-8"))
        except Exception:
            pass
        tar = hh.hf_hub_download(repo_id=HF_REPO, filename=HF_FILE,
                                 repo_type="model", token=HF_TOKEN)
    except Exception as e:
        say("build", f"HF indisponível ({e}); vou compilar")
        return False
    _untar_to(tar, dst)
    if _validate_server(os.path.join(dst, "llama-server")):
        say("build", f"build restaurado do HF e válido "
                     f"(CUDA {meta.get('cuda', '?')}): {os.path.join(dst, 'llama-server')}")
        write_status(build_cache={"transport": "hf", "repo": HF_REPO,
                                  "file": HF_FILE, "cuda": meta.get("cuda"),
                                  "restored": True})
        return True
    say("build", "build do HF inválido/incompatível; vou compilar")
    return False


def restore_build():
    if BUILD_CACHE == "hf":
        return _restore_hf()
    src = _cache_bin()
    if not os.path.exists(os.path.join(src, "llama-server")):
        return False
    dst = _bin_dir()
    os.makedirs(dst, exist_ok=True)
    say("build", f"restaurando build do cache: {src}")
    try:
        run(f"cp -rL {src}/. {dst}/", "build")
    except RuntimeError as e:
        say("build", f"falha ao copiar cache ({e}); vou compilar")
        return False
    run(f"chmod -R a+rX {dst}", "build")
    _fix_exec(dst)
    server = os.path.join(dst, "llama-server")
    if _validate_server(server):
        say("build", f"build restaurado e válido: {server}")
        write_status(build_cache={"dir": BUILD_CACHE_DIR, "restored": True})
        return True
    say("build", "build do cache inválido/incompatível; vou compilar")
    return False


def save_build():
    if BUILD_CACHE == "hf":
        return _save_hf()
    src = _bin_dir()
    if not os.path.exists(os.path.join(src, "llama-server")):
        say("build", "sem binário local para cachear")
        return False
    if not drive_ready():
        say("build", "Drive não montado; cache ignorado (use colab drivemount)")
        return False
    dst = _cache_bin()
    os.makedirs(dst, exist_ok=True)
    say("build", f"cacheando build -> {dst}")
    run(f"cp -rL {src}/. {dst}/", "build")
    run(f"chmod -R a+rX {dst}", "build")
    _fix_exec(dst)
    meta = {"cuda": _cuda_version(), "arch": "89", "date": _stamp()}
    with open(BUILD_CACHE_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    say("build", f"build cacheado (CUDA {meta['cuda']})")
    write_status(build_cache={"dir": BUILD_CACHE_DIR, "cuda": meta["cuda"],
                              "cached": True})
    return True


def _prebuilt():
    """Importa prebuilt.py, que é enviado junto com este arquivo.

    `colab exec` roda em célula IPython: não existe `__file__`.
    """
    this = globals().get("__file__") or "/content/colabctl.py"
    caminhos = [os.path.dirname(os.path.abspath(this)), BASE]
    for p in caminhos:
        if p and os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import prebuilt
    return prebuilt


def server_env():
    """Env do llama-server: binário, runtime CUDA e driver NVIDIA.

    O Colab guarda libcuda.so.1 em /usr/lib64-nvidia. Fora do LD_LIBRARY_PATH,
    o llama.cpp sobe em CPU sem avisar.
    """
    libs = [_bin_dir()]
    if os.path.isdir(CUDA_RUNTIME):
        try:
            libs += _prebuilt().runtime_lib_dirs(CUDA_RUNTIME)
        except Exception:
            libs.append(CUDA_RUNTIME)
    libs += [d for d in DRIVER_LIB_DIRS if os.path.isdir(d)]
    atual = os.environ.get("LD_LIBRARY_PATH")
    if atual:
        libs.append(atual)
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = os.pathsep.join(dict.fromkeys(libs))
    return env


def check_gpu_visible():
    """Falha cedo se o llama.cpp não vê a GPU (evita CPU silencioso)."""
    try:
        ok, msg = _prebuilt().verify_gpu(_bin_dir(), server_env())
    except Exception as e:
        ok, msg = False, str(e)
    if ok:
        say("serve", f"GPU visível: {msg}")
        return
    if os.environ.get("Q4_ALLOW_CPU", "").strip().lower() in ("1", "true", "yes"):
        say("serve", f"AVISO: GPU não visível ({msg}); seguindo em CPU por Q4_ALLOW_CPU")
        return
    raise RuntimeError(
        f"GPU não visível para o llama.cpp ({msg}). Defina LD_LIBRARY_PATH com "
        f"/usr/lib64-nvidia ou use Q4_ALLOW_CPU=1 para aceitar CPU")


def cmd_engine(opts):
    """Instala o motor pronto e confirma que a GPU aparece."""
    pb = _prebuilt()
    tag = getattr(opts, "engine_tag", None) or pb.TAG
    flavor = getattr(opts, "engine_flavor", None) or None
    gpu = pb.detect_gpu()
    say("engine", f"GPU: {gpu.get('name', '?')} | cc {gpu.get('cc', '?')} | "
                  f"build alvo {flavor or pb.pick_flavor(gpu)}")
    bindir = pb.install_engine(BUILD_DIR, tag=tag, flavor=flavor)
    env = server_env()
    ok, msg = pb.validate(bindir, env)
    say("engine", f"binário: {'ok' if ok else 'FALHOU'} ({msg})")
    visivel, detalhe = pb.verify_gpu(bindir, env)
    write_status(engine={"mode": "prebuilt", "tag": tag, "bindir": bindir,
                         "gpu": gpu, "gpu_visible": visivel,
                         "detail": detalhe})
    if not visivel:
        raise RuntimeError(f"GPU não visível: {detalhe}")
    say("engine", f"GPU visível: {detalhe}")


def ensure_build():
    if os.path.exists(SERVER):
        say("build", f"binário já existe: {SERVER}")
        return
    if ENGINE == "prebuilt":
        try:
            _prebuilt().install_engine(BUILD_DIR)
            say("build", f"motor pronto (sem compilar): {SERVER}")
            return
        except Exception as e:
            say("build", f"binário pronto falhou ({e}); compilando da fonte")
    if BUILD_CACHE in ("drive", "hf") and restore_build():
        return
    env = os.environ.copy()
    env["CUDACXX"] = "/usr/local/cuda/bin/nvcc"
    env["PATH"] = "/usr/local/cuda/bin:" + env["PATH"]
    if not os.path.isdir(LLAMA_DIR):
        run(f"git clone --depth 1 https://github.com/ggml-org/llama.cpp {LLAMA_DIR}", "build")
    run(f"cmake -S {LLAMA_DIR} -B {BUILD_DIR} "
        "-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 -DLLAMA_CURL=ON "
        "-DGGML_NATIVE=OFF -DCMAKE_BUILD_TYPE=Release", "build")
    run(f"cmake --build {BUILD_DIR} --config Release -j $(nproc) "
        "--target llama-server llama-cli", "build")
    say("build", "compilado")
    if BUILD_CACHE in ("drive", "hf"):
        save_build()


# --------------------------------------------------------------------------- #
# Servidor
# --------------------------------------------------------------------------- #
def build_command(profile):
    cmd = [
        SERVER, "-m", profile["_model"], "--alias", ALIAS,
        "--host", HOST, "--port", str(PORT),
        "-ngl", str(profile["ngl"]), "-c", str(profile["ctx"]),
        "-fa", "on", "-ctk", profile["ctk"], "-ctv", profile["ctv"],
        "-np", "1", "-b", "2048", "-ub", "512", "--jinja",
        "-ot", "per_layer_token_embd=CPU",
        "--load-mode", "mmap", "--lazy-mode", "on",
        "--spec-type", "draft-mtp", "--spec-draft-n-max", "2",
        "--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0",
        "--no-context-shift",
    ]
    return cmd


def stop_server(quiet=False):
    killed = []
    pids = []
    if os.path.exists(PIDFILE):
        try:
            pids.append(int(open(PIDFILE).read().strip()))
        except Exception:
            pass
    pids += [s["pid"] for s in find_servers()]
    for pid in dict.fromkeys(pids):
        if not pid_alive(pid):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except OSError:
            pass
    for _ in range(20):
        if not any(pid_alive(p) for p in killed):
            break
        time.sleep(0.5)
    for pid in killed:
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        os.remove(PIDFILE)
    except FileNotFoundError:
        pass
    if killed and not quiet:
        say("serve", f"encerrado(s): {killed}")


def start_server(profile):
    stop_server(quiet=True)
    _ensure_dirs()
    logpath = os.path.join(LOGS, datetime.now().strftime("server-%Y%m%d-%H%M%S.log"))
    cmd = build_command(profile)
    say("serve", "comando: " + " ".join(cmd), command=cmd)
    with open(logpath, "w", encoding="utf-8") as logf:
        proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT,
                                text=True, env=server_env())
    with open(PIDFILE, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    write_status(phase="serve", pid=proc.pid, server_log=logpath,
                 profile=profile["_name"], ctx=profile["ctx"],
                 quant=profile["quant"], model=profile["_model"], command=cmd)
    return proc, logpath


def wait_ready(proc, logpath, timeout=1800):
    t0 = time.time()
    last = -1
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            event("serve", "servidor morreu durante a carga")
            return False
        if health_ok():
            code, body = http(f"http://127.0.0.1:{PORT}/v1/models")
            if code == 200:
                say("ready", f"servidor pronto em {time.time()-t0:.0f}s")
                return True
        elapsed = int(time.time() - t0)
        if elapsed - last >= 15:
            last = elapsed
            say("serve", f"carregando... {elapsed}s")
            write_status(phase="serve", load_elapsed_s=elapsed)
        time.sleep(3)
    event("serve", "timeout esperando /health", timeout=timeout)
    return False


def supervise(proc):
    say("ready", f"no ar (PID {proc.pid}); Ctrl-C para parar a supervisão")
    write_status(phase="ready", health=True)
    try:
        while True:
            if proc.poll() is not None:
                say("error", "servidor morreu")
                write_status(phase="error", health=False, last_error="server exited")
                return
            vram = vram_used_gb()
            write_status(phase="ready", health=True, vram_used_gb=vram, pid=proc.pid)
            event("heartbeat", "ok", vram_used_gb=vram)
            time.sleep(15)
    except KeyboardInterrupt:
        say("ready", f"supervisão interrompida; servidor segue no ar (PID {proc.pid})")
        event("ready", "supervisão interrompida pelo usuário (servidor mantido)")


def supervise_external(pid):
    say("ready", f"observando servidor externo (PID {pid}); Ctrl-C para sair")
    try:
        while True:
            if not pid_alive(pid) or not health_ok():
                say("error", "servidor externo caiu")
                write_status(phase="error", health=False, last_error="external server died")
                return
            write_status(phase="ready", health=True, vram_used_gb=vram_used_gb(), pid=pid)
            event("heartbeat", "ok", pid=pid, vram_used_gb=vram_used_gb())
            time.sleep(15)
    except KeyboardInterrupt:
        say("ready", "saiu da supervisão (servidor mantido)")


# --------------------------------------------------------------------------- #
# Comandos
# --------------------------------------------------------------------------- #
def cmd_preflight(opts):
    say("preflight", "checando hardware")
    g = gpu_info()
    if not g:
        say("preflight", "nvidia-smi não encontrado")
    else:
        for k, v in g.items():
            print(f"  {k:<8}: {v}")
        if "L4" not in g.get("name", "").upper():
            say("preflight", f"AVISO: GPU não é L4 ({g.get('name')})")
        if g.get("cc") != "8.9":
            say("preflight", f"AVISO: compute cap {g.get('cc')} (esperado 8.9)")
    mem = open("/proc/meminfo").read()
    import re
    ram_gb = int(re.search(r"MemTotal:\s+(\d+)", mem).group(1)) / 1024 / 1024
    free_gb = shutil.disk_usage(BASE if os.path.isdir(BASE) else "/").free / 1e9
    print(f"  {'ram':<8}: ~{ram_gb:.0f} GB")
    print(f"  {'disk':<8}: {free_gb:.0f} GB livres")
    for t in ("git", "cmake", "nvcc"):
        print(f"  {t:<8}: {shutil.which(t) or 'NÃO ENCONTRADO'}")
    if BUILD_CACHE == "hf":
        if hf_ready():
            print(f"  {'cache':<8}: hf {HF_REPO}/{HF_FILE}")
        else:
            say("preflight", "cache=hf mas Q4_HF_REPO/Q4_HF_TOKEN ausente")
    elif BUILD_CACHE == "drive":
        if drive_ready():
            print(f"  {'cache':<8}: drive montado -> {BUILD_CACHE_DIR}")
        else:
            say("preflight", "cache=drive mas Drive não montado; "
                             "rode: colab drivemount -s <sess>")
    write_status(phase="preflight", gpu=g, ram_gb=round(ram_gb, 1),
                 disk_free_gb=round(free_gb, 1))


def cmd_start(opts):
    global BUILD_CACHE, BUILD_CACHE_DIR, BUILD_CACHE_META, HF_REPO, HF_FILE
    bc = getattr(opts, "build_cache", None)
    if bc:
        BUILD_CACHE = bc.strip().lower()
    cd = getattr(opts, "cache_dir", None)
    if cd:
        BUILD_CACHE_DIR = cd
        BUILD_CACHE_META = os.path.join(BUILD_CACHE_DIR, "META.json")
    hr = getattr(opts, "hf_repo", None)
    if hr:
        HF_REPO = hr.strip()
    hf = getattr(opts, "hf_file", None)
    if hf:
        HF_FILE = hf.strip()
    name = opts.profile if opts.profile in PROFILES else DEFAULT_PROFILE
    if opts.profile not in PROFILES:
        say("start", f"perfil '{opts.profile}' inválido; usando {DEFAULT_PROFILE}")
    profile = dict(PROFILES[name])
    profile["_name"] = name

    write_status(phase="start", profile=name, ctx=profile["ctx"],
                 quant=profile["quant"], started_at=_stamp())
    ensure_statusd()

    running = live_server()
    if running and running.get("healthy") and not opts.restart:
        prof = running.get("profile")
        write_status(phase="ready", pid=running["pid"], health=True,
                     profile=prof, ctx=running.get("ctx"),
                     model=running.get("model"), adopted=True)
        say("ready", f"servidor já no ar e saudável (PID {running['pid']}); adotado")
        if prof != name:
            say("ready", f"ATENÇÃO: rodando {prof} (ctx {running.get('ctx')}); "
                         f"pedido {name} (ctx {profile['ctx']}). Use --restart para trocar.")
        if opts.supervise:
            supervise_external(running["pid"])
        return

    if running and opts.restart:
        say("start", "reiniciando servidor existente (--restart)")
        stop_server(quiet=True)

    cmd_preflight(opts)
    ensure_build()
    check_gpu_visible()
    profile["_model"] = download_model(profile)
    proc, logpath = start_server(profile)
    ok = wait_ready(proc, logpath)
    if not ok:
        tail = ""
        try:
            tail = open(logpath, errors="ignore").read()[-2000:]
        except Exception:
            pass
        print(tail, flush=True)
        write_status(phase="error", last_error="server failed to become ready")
        raise SystemExit(1)
    write_status(phase="ready", health=True, vram_used_gb=vram_used_gb())
    if opts.supervise:
        supervise(proc)


def _tracked_pid():
    try:
        return int(open(PIDFILE).read().strip())
    except Exception:
        return None


def _infer_quant(model):
    low = (model or "").lower()
    for p in PROFILES.values():
        if p["quant"].lower() in low:
            return p["quant"]
    return None


def _as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def _status_dict():
    s = read_status()
    running = live_server()
    if running:
        pid = running["pid"]
        model = running.get("model") or s.get("model")
        data = {
            "phase": "ready" if running.get("healthy") else "unhealthy",
            "pid": pid,
            "pid_alive": pid_alive(pid),
            "uptime": pid_uptime(pid),
            "health": bool(running.get("healthy")),
            "profile": running.get("profile") or s.get("profile"),
            "ctx": _as_int(running.get("ctx") or s.get("ctx")),
            "model": os.path.basename(model) if model else None,
            "model_path": model,
            "quant": _infer_quant(model) or s.get("quant"),
            "vram_used_gb": vram_used_gb(),
            "port": PORT,
            "server_log": s.get("server_log"),
            "progress": s.get("progress"),
            "adopted": _tracked_pid() != pid,
            "updated_at": _stamp(),
        }
    else:
        pid = s.get("pid")
        data = {
            "phase": s.get("phase", "stopped"),
            "pid": pid,
            "pid_alive": bool(pid and pid_alive(pid)),
            "uptime": pid_uptime(pid) if pid and pid_alive(pid) else None,
            "health": False,
            "profile": s.get("profile"),
            "ctx": _as_int(s.get("ctx")),
            "model": os.path.basename(s["model"]) if s.get("model") else None,
            "model_path": s.get("model"),
            "quant": s.get("quant") or _infer_quant(s.get("model")),
            "vram_used_gb": vram_used_gb(),
            "port": PORT,
            "server_log": s.get("server_log"),
            "progress": s.get("progress"),
            "adopted": s.get("adopted", False),
            "last_error": s.get("last_error"),
            "updated_at": _stamp(),
        }
    return data


def _status_lines(d):
    line = "-" * 58
    out = [line, f" colabctl — {ALIAS}", line]
    out.append(f" FASE      : {d['phase']}")
    out.append(f" PERFIL    : {d.get('profile')}  (ctx {d.get('ctx')})")
    out.append(f" MODELO    : {d.get('model')}")
    if d.get("quant"):
        out.append(f" QUANT     : {d.get('quant')}")
    out.append(f" PID       : {d.get('pid')}  ({'vivo' if d.get('pid_alive') else 'parado'})"
               + (f"  uptime {d['uptime']}" if d.get("uptime") else ""))
    out.append(f" SAÚDE     : {'ok' if d.get('health') else 'off'}"
               + ("   [adotado]" if d.get("adopted") else ""))
    vram = d.get("vram_used_gb")
    if vram is not None:
        out.append(f" VRAM      : {vram} GB em uso")
    prog = d.get("progress")
    if prog:
        if prog.get("pct") is not None:
            out.append(f" DOWNLOAD  : {prog['bytes']/1e9:.2f}/{prog['total']/1e9:.2f} GB "
                       f"({prog['pct']:.0f}%)")
        else:
            out.append(f" DOWNLOAD  : {prog['bytes']/1e9:.2f} GB")
    if d.get("server_log"):
        out.append(f" LOG       : {d['server_log']}")
    if d.get("last_error"):
        out.append(f" ERRO      : {d['last_error']}")
    out.append(f" ACESSO    : ssh -N -L {FORWARD_PORT}:127.0.0.1:{PORT} colab-<sess>  "
               f"-> http://127.0.0.1:{FORWARD_PORT}/v1")
    out.append(f" STATUS    : http://127.0.0.1:18099/  (via colab-access.sh)")
    out.append(f" ATUALIZADO: {d['updated_at']}")
    out.append(line)
    return out


def _render_status(d):
    print("\n".join(_status_lines(d)))


def cmd_status(opts):
    interval = opts.interval
    first = True
    try:
        while True:
            d = _status_dict()
            persist = {k: d[k] for k in ("health", "pid", "vram_used_gb", "profile",
                                         "ctx", "quant", "adopted") if d.get(k) is not None}
            if d.get("model_path"):
                persist["model"] = d["model_path"]
            write_status(**persist)
            if opts.json:
                print(json.dumps(d, ensure_ascii=False, indent=2))
            else:
                if not first:
                    print("\033[H\033[2J", end="")
                _render_status(d)
            first = False
            if not opts.watch:
                return
            time.sleep(interval)
    except KeyboardInterrupt:
        return


def _tail(path, n=50, follow=False):
    try:
        with open(path, "r", errors="ignore") as f:
            lines = f.readlines()
    except FileNotFoundError:
        print(f"(arquivo não existe: {path})")
        return
    if not lines and not follow:
        print(f"(vazio: {path})")
        return
    for line in lines[-n:]:
        print(line.rstrip("\n"))
    if not follow:
        return
    try:
        with open(path, "r", errors="ignore") as f:
            f.seek(0, os.SEEK_END)
            while True:
                chunk = f.readline()
                if chunk:
                    print(chunk.rstrip("\n"), flush=True)
                else:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        return


def cmd_logs(opts):
    if opts.which == "events":
        _tail(EVENTS, opts.lines, opts.follow)
    else:
        s = read_status()
        path = s.get("server_log")
        if not path or not os.path.exists(path):
            candidates = sorted(glob.glob(os.path.join(LOGS, "server-*.log")))
            path = candidates[-1] if candidates else None
        if not path:
            print("(nenhum log de servidor ainda)")
            return
        print(f"# {path}")
        _tail(path, opts.lines, opts.follow)


def cmd_stop(opts):
    stop_server(quiet=False)
    try:
        pid = int(open(STATUS_PID).read().strip())
        if pid_alive(pid):
            os.kill(pid, signal.SIGTERM)
            say("stop", f"statusd encerrado (PID {pid})")
    except Exception:
        pass
    for p in (STATUS_PID,):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    write_status(phase="stopped", pid=None, health=False, adopted=False)
    say("stop", "tudo parado")


def cmd_access(opts):
    s = read_status()
    ctx = s.get("ctx") or PROFILES[DEFAULT_PROFILE]["ctx"]
    base = f"http://127.0.0.1:{FORWARD_PORT}/v1"
    print(f"baseURL : {base}")
    print(f"apiKey  : sk-no-key-required")
    print(f"modelo  : {ALIAS}")
    print(f"status  : http://127.0.0.1:18099/  (via ./colab-watch.sh)")
    print()
    print("No seu PC, abra o forward (1 vez):")
    print(f"  ./colab-access.sh <sessao> {FORWARD_PORT} {PORT}")
    print()
    print("Depois cole em ~/.config/opencode/opencode.json:")
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            "colab": {
                "npm": "@ai-sdk/openai-compatible",
                "name": f"Qwen4 L4 {s.get('profile', DEFAULT_PROFILE)}",
                "options": {"baseURL": base, "apiKey": "sk-no-key-required"},
                "models": {
                    ALIAS: {
                        "name": f"Qwen4-35B-A3B {s.get('profile', DEFAULT_PROFILE)}",
                        "limit": {"context": ctx, "output": min(32768, ctx // 2)},
                    }
                },
            }
        },
        "model": f"colab/{ALIAS}",
    }
    print(json.dumps(cfg, indent=2, ensure_ascii=False))


def cmd_statusd(opts):
    """Serve o status via HTTP para ser lido pelo port-forward SSH.

    Necessário porque o runtime do Colab aceita só uma conexão SSH por vez:
    com o forward aberto, `colab ssh`/`colab exec` recebem 429.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    port = opts.http or STATUS_PORT
    _ensure_dirs()
    with open(STATUS_PID, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            d = _status_dict()
            persist = {k: d[k] for k in ("health", "pid", "vram_used_gb", "profile",
                                         "ctx", "quant", "adopted") if d.get(k) is not None}
            if d.get("model_path"):
                persist["model"] = d["model_path"]
            write_status(**persist)
            want_json = self.path.startswith("/json") or \
                "application/json" in self.headers.get("Accept", "")
            if want_json:
                body = json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8")
                ctype = "application/json"
            else:
                body = "\n".join(_status_lines(d)).encode("utf-8")
                ctype = "text/plain; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    say("statusd", f"HTTP de status em 127.0.0.1:{port} (JSON em /json)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def ensure_statusd():
    pid = None
    try:
        pid = int(open(STATUS_PID).read().strip())
    except Exception:
        pass
    if pid and pid_running(pid):
        return pid
    this = globals().get("__file__") or "/content/colabctl.py"
    if not os.path.exists(this):
        this = "/content/colabctl.py"
    _ensure_dirs()
    logpath = os.path.join(LOGS, "statusd.log")
    # Não herdar Q4_* do kernel, senão o filho roda o comando errado.
    env = {k: v for k, v in os.environ.items() if not k.startswith("Q4_")}
    with open(logpath, "a", encoding="utf-8") as lf:
        p = subprocess.Popen([sys.executable, this, "statusd", "--port", str(STATUS_PORT)],
                             stdout=lf, stderr=subprocess.STDOUT, env=env,
                             start_new_session=True)
    with open(STATUS_PID, "w", encoding="utf-8") as f:
        f.write(str(p.pid))
    say("statusd", f"iniciado (PID {p.pid}, porta {STATUS_PORT})")
    return p.pid


def _pull_to(dest):
    if BUILD_CACHE == "hf":
        ok = _restore_hf(dest)
        say("build", f"pull para {dest}: {'OK' if ok else 'INVÁLIDO'}")
        return ok
    src = _cache_bin()
    if not os.path.exists(os.path.join(src, "llama-server")):
        say("build", f"cache vazio: {src}")
        return False
    os.makedirs(dest, exist_ok=True)
    run(f"cp -rL {src}/. {dest}/", "build")
    run(f"chmod -R a+rX {dest}", "build")
    _fix_exec(dest)
    server = os.path.join(dest, "llama-server")
    ok = _validate_server(server)
    say("build", f"pull para {dest}: {'OK' if ok else 'INVÁLIDO'}")
    return ok


def _build_cache_done(opts, ok):
    print(f"[build-cache] {'OK' if ok else 'FALHOU'}", flush=True)
    if getattr(opts, "kernel", False):
        return
    raise SystemExit(0 if ok else 1)


def cmd_build_cache(opts):
    action = getattr(opts, "build_action", None) or "status"
    if action in ("push", "pull"):
        try:
            if action == "push":
                ok = save_build()
            else:
                dest = getattr(opts, "dest", None)
                ok = _pull_to(dest) if dest else restore_build()
        except Exception as e:
            say("build-cache", str(e))
            ok = False
        _build_cache_done(opts, ok)
        return
    cached = os.path.join(_cache_bin(), "llama-server")
    print(f"  transport : {BUILD_CACHE}")
    print(f"  cache_dir : {BUILD_CACHE_DIR}")
    print(f"  drive ok  : {drive_ready()}")
    if BUILD_CACHE == "hf":
        print(f"  hf repo   : {HF_REPO or '(não definido)'}")
        print(f"  hf file   : {HF_FILE}")
        print(f"  hf token  : {'definido' if HF_TOKEN else 'AUSENTE'}")
        if hf_ready():
            try:
                hh = _hf_lib()
                exists = hh.HfApi().file_exists(
                    repo_id=HF_REPO, filename=HF_FILE, repo_type="model",
                    token=HF_TOKEN)
                print(f"  hf remote : {'sim' if exists else 'não'}")
            except Exception as e:
                print(f"  hf remote : ? ({e})")
    print(f"  local bin : {'sim' if os.path.exists(SERVER) else 'não'}")
    print(f"  cache bin : {'sim' if os.path.exists(cached) else 'não'}")
    if os.path.exists(BUILD_CACHE_META):
        try:
            meta = json.load(open(BUILD_CACHE_META, encoding="utf-8"))
            print(f"  META      : {json.dumps(meta, ensure_ascii=False)}")
        except Exception:
            pass
    try:
        write_status(build_cache={"transport": BUILD_CACHE, "dir": BUILD_CACHE_DIR,
                                  "drive": drive_ready(), "hf": hf_ready(),
                                  "local": os.path.exists(SERVER),
                                  "cached": os.path.exists(cached)})
    except Exception:
        pass


COMMANDS = {
    "preflight": cmd_preflight,
    "engine": cmd_engine,
    "start": cmd_start,
    "status": cmd_status,
    "statusd": cmd_statusd,
    "logs": cmd_logs,
    "stop": cmd_stop,
    "access": cmd_access,
    "build-cache": cmd_build_cache,
}


def _envbool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def dispatch(opts):
    fn = COMMANDS.get(opts.cmd)
    if not fn:
        print(f"comando inválido: {opts.cmd}. Opções: {', '.join(COMMANDS)}")
        raise SystemExit(2)
    try:
        fn(opts)
    except RuntimeError as e:
        say("error", str(e))
        raise SystemExit(1)


def main(argv=None):
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    env_cmd = os.environ.get("Q4_CMD")
    # Modo colab exec: sem argv útil, tudo vem de Q4_*. Se veio um subcomando
    # de verdade no argv (ex.: 'statusd'), ele tem prioridade.
    if env_cmd and not (argv and argv[0] in COMMANDS):
        opts = SimpleNamespace(
            cmd=env_cmd,
            profile=os.environ.get("Q4_PROFILE", DEFAULT_PROFILE),
            restart=_envbool("Q4_RESTART"),
            supervise=_envbool("Q4_SUPERVISE"),
            json=_envbool("Q4_JSON"),
            watch=_envbool("Q4_WATCH"),
            follow=_envbool("Q4_FOLLOW"),
            which=os.environ.get("Q4_LOG", "server"),
            lines=int(os.environ.get("Q4_LINES", "50")),
            interval=float(os.environ.get("Q4_INTERVAL", "5")),
            build_action=os.environ.get("Q4_BUILD_ACTION", "status"),
            dest=os.environ.get("Q4_CACHE_DEST"),
            build_cache=os.environ.get("Q4_BUILD_CACHE"),
            cache_dir=os.environ.get("Q4_BUILD_CACHE_DIR"),
            hf_repo=os.environ.get("Q4_HF_REPO"),
            hf_file=os.environ.get("Q4_HF_FILE"),
            engine_tag=os.environ.get("Q4_TAG"),
            engine_flavor=os.environ.get("Q4_FLAVOR"),
            kernel=True,
        )
        dispatch(opts)
        return

    ap = argparse.ArgumentParser(
        prog="colabctl",
        description="Controla o llama-server (Qwen4) no Colab com estado auditável.",
        epilog="Perfis: " + ", ".join(PROFILES),
    )
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("preflight", help="checa hardware")

    p = sub.add_parser("engine", help="instala o llama.cpp pronto e checa a GPU")
    p.add_argument("--tag", dest="engine_tag", default=None,
                   help="tag de build do llama.cpp (padrão: prebuilt.TAG)")
    p.add_argument("--flavor", dest="engine_flavor", default=None,
                   choices=["cuda-12.8", "cuda-13.5", "vulkan", "cpu"])

    p = sub.add_parser("start", help="sobe/adota o servidor")
    p.add_argument("--profile", default=DEFAULT_PROFILE, choices=list(PROFILES))
    p.add_argument("--restart", action="store_true", help="reinicia mesmo se já estiver no ar")
    p.add_argument("--supervise", dest="supervise", action="store_true",
                   help="fica observando em primeiro plano após 'ready'")
    p.add_argument("--build-cache", dest="build_cache",
                   choices=["off", "drive", "hf"], default=None,
                   help="cachê do build do llama.cpp")
    p.add_argument("--cache-dir", dest="cache_dir", default=None,
                   help="diretório do cachê do build (drive)")
    p.add_argument("--hf-repo", dest="hf_repo", default=None,
                   help="repo HF do build (ex.: usuario/qwen4-llama-build)")
    p.add_argument("--hf-file", dest="hf_file", default=None,
                   help="nome do arquivo do build no HF")
    p.set_defaults(supervise=False)

    p = sub.add_parser("status", help="retrato do estado")
    p.add_argument("--json", action="store_true")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--interval", type=float, default=5.0)

    p = sub.add_parser("statusd", help="serve o status via HTTP (para o port-forward)")
    p.add_argument("--port", dest="http", type=int, default=STATUS_PORT)

    p = sub.add_parser("logs", help="logs do servidor ou eventos")
    p.add_argument("--events", dest="which", action="store_const", const="events",
                   default="server")
    p.add_argument("-n", "--lines", type=int, default=50)
    p.add_argument("-f", "--follow", action="store_true")

    sub.add_parser("stop", help="para o servidor")
    sub.add_parser("access", help="imprime baseURL e config do opencode")

    p = sub.add_parser("build-cache", help="cache do build do llama.cpp (Drive ou HF)")
    p.add_argument("build_action", nargs="?", default="status",
                   choices=["status", "push", "pull"])
    p.add_argument("--dest", default=None,
                   help="(pull) copia para este diretório em vez de build/bin")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return
    dispatch(args)


if __name__ == "__main__" or os.environ.get("Q4_CMD"):
    main()
