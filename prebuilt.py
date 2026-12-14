#!/usr/bin/env python3
"""Instala o llama.cpp pronto (sem compilar) e escolhe o build certo por GPU.

Substitui ensure_build/save_build/restore_build/_tar_dir_to/_untar_to e o
`build-cache` inteiro do colabctl.

Fatos medidos/verificados em 2026-12-14:

  * o release "latest" do llama.cpp não tem binário; os binários ficam nas
    tags de build (ex.: b13267);
  * o build oficial cobre todo o conjunto de arquiteturas do CMake padrão
    (75, 80, 86, 89, 90, 103, 120), então L4 (8.9), T4 (7.5), A100 (8.0),
    H100 (9.0) e G4/Blackwell (12.0) rodam o mesmo tarball;
  * o tarball oficial é compilado com RPATH `$ORIGIN`, então as libs vizinhas
    resolvem sozinhas (o da ai-dock não: exige NCCL);
  * o runtime CUDA (cudart/cublas) vem num tarball separado (~594 MB) e só é
    preciso quando a VM não tem `libcudart.so.12`;
  * o build CUDA 13.5 não cobre Pascal (6.1). Para GPU antiga, usar 12.8;
  * no Colab, `libcuda.so.1` fica em /usr/lib64-nvidia, fora do LD_LIBRARY_PATH
    de processos em background: sem esse caminho o llama.cpp cai em CPU em
    silêncio.

Uso na VM:
    python3 prebuilt.py engine --build /content/llama.cpp/build
    python3 prebuilt.py check  --build /content/llama.cpp/build
    python3 prebuilt.py gpu
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

# Tag fixa e reprodutível. Não use "latest": não publica binário.
TAG = "b13267"
OWNER = "ggml-org"
REPO = "llama.cpp"

MARKER = ".prebuilt.json"
FLAVORS = {
    "cuda-12.8": "llama-{tag}-bin-ubuntu-cuda-12.8-x64.tar.gz",
    "cuda-13.5": "llama-{tag}-bin-ubuntu-cuda-13.5-x64.tar.gz",
    "vulkan": "llama-{tag}-bin-ubuntu-vulkan-x64.tar.gz",
    "cpu": "llama-{tag}-bin-ubuntu-x64.tar.gz",
}
CUDART = {
    "cuda-12.8": "cudart-llama-{tag}-bin-ubuntu-cuda-12.8-x64.tar.gz",
    "cuda-13.5": "cudart-llama-{tag}-bin-ubuntu-cuda-13.5-x64.tar.gz",
}

# GPU do Colab (e outras) -> compute capability.
GPUS = [
    (r"\bT4\b", "7.5", "Turing"),
    (r"\bL4\b", "8.9", "Ada"),
    (r"A100", "8.0", "Ampere"),
    (r"H100|H200", "9.0", "Hopper"),
    (r"PRO 6000|G4\b", "12.0", "Blackwell"),
    (r"B100|B200|GB200", "10.0", "Blackwell"),
    (r"RTX 50", "12.0", "Blackwell"),
    (r"RTX 40", "8.9", "Ada"),
    (r"RTX 30|A10|A40", "8.6", "Ampere"),
    (r"V100", "7.0", "Volta"),
    (r"P100|P40|P4", "6.0", "Pascal"),
]

# Arquiteturas cobertas pelo build oficial (CMake padrão do ggml-cuda).
OFFICIAL_ARCHS = {"5.0", "6.0", "6.1", "7.0", "7.5", "8.0", "8.6", "8.9",
                  "9.0", "10.3", "12.0"}
# CUDA 13.5 abandonou Pascal (6.x).
ARCHS_BY_FLAVOR = {
    "cuda-12.8": OFFICIAL_ARCHS,
    "cuda-13.5": {a for a in OFFICIAL_ARCHS if not a.startswith("6.")},
    "vulkan": OFFICIAL_ARCHS,
    "cpu": set(),
}

# Onde o Colab guarda o driver. Sem isto: fallback silencioso para CPU.
NVIDIA_LIB_DIRS = ["/usr/lib64-nvidia", "/usr/local/nvidia/lib64"]


# --------------------------------------------------------------------------- #
# GPU
# --------------------------------------------------------------------------- #
def detect_gpu():
    """Nome, compute capability e VRAM, sem depender de torch."""
    q = "name,memory.total,compute.cap" if _has_compute_cap() else "name,memory.total"
    out = subprocess.run(
        f"nvidia-smi --query-gpu={q} --format=csv,noheader",
        shell=True, text=True, capture_output=True).stdout.strip()
    if not out:
        return {}
    partes = [x.strip() for x in out.splitlines()[0].split(",")]
    nome, vram = partes[0], partes[1]
    cc = partes[2] if len(partes) > 2 else _cc_from_name(nome)
    return {"name": nome, "vram": vram, "cc": cc,
            "family": _family(nome), "count": len(out.splitlines())}


def _has_compute_cap():
    p = subprocess.run("nvidia-smi --query-gpu=compute.cap --format=csv,noheader",
                       shell=True, text=True, capture_output=True)
    return p.returncode == 0 and "N/A" not in p.stdout


def _family(nome):
    for padrao, cc, fam in GPUS:
        if re.search(padrao, nome, re.I):
            return f"{fam} ({cc})"
    return "desconhecida"


def _cc_from_name(nome):
    for padrao, cc, _ in GPUS:
        if re.search(padrao, nome, re.I):
            return cc
    return ""


def pick_flavor(gpu=None):
    """Build que cobre a GPU. cuda-12.8 cobre todas as GPUs do Colab."""
    gpu = gpu if gpu is not None else detect_gpu()
    cc = (gpu or {}).get("cc") or ""
    if cc and cc not in OFFICIAL_ARCHS:
        print(f"[prebuilt] AVISO: compute capability {cc} não está no build "
              f"oficial; o llama.cpp vai usar PTX ou cair em CPU", flush=True)
    return "cuda-12.8"


# --------------------------------------------------------------------------- #
# Download / extração
# --------------------------------------------------------------------------- #
def asset_url(tag, filename):
    return (f"https://github.com/{OWNER}/{REPO}/releases/download/{tag}/"
            f"{filename}")


def sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url, dest, expect_sha=None):
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    tmp = dest + ".part"
    print(f"[prebuilt] baixando {url}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            block = r.read(1 << 20)
            if not block:
                break
            f.write(block)
            done += len(block)
            if total:
                print(f"\r[prebuilt] {done/1e6:.0f}/{total/1e6:.0f} MB "
                      f"({100*done/total:.0f}%)", end="", flush=True)
    print(flush=True)
    os.replace(tmp, dest)
    if expect_sha:
        got = sha256(dest)
        if got != expect_sha:
            os.remove(dest)
            raise RuntimeError(f"sha256 não confere: esperado {expect_sha}, veio {got}")
    return dest


def _extract_to(tar_path, dest):
    """Extrai e devolve o diretório que contém os binários."""
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(tar_path) as tf:
        tf.extractall(dest, filter="data")
    return _find_bindir(dest) or dest


def _find_bindir(root):
    for base, _dirs, files in os.walk(root):
        if "llama-server" in files:
            return base
    return None


def _merge_into(src, dest):
    """Move o conteúdo de src para dest (aceita dest não vazio)."""
    os.makedirs(dest, exist_ok=True)
    for item in os.listdir(src):
        alvo = os.path.join(dest, item)
        if os.path.isdir(os.path.join(src, item)):
            shutil.copytree(os.path.join(src, item), alvo, dirs_exist_ok=True)
        else:
            os.replace(os.path.join(src, item), alvo)


# --------------------------------------------------------------------------- #
# Ambiente e validação
# --------------------------------------------------------------------------- #
def _nvidia_lib_dirs():
    return [d for d in NVIDIA_LIB_DIRS if os.path.isdir(d)]


def runtime_lib_dirs(root):
    """Diretórios com libcudart sob `root`.

    O tarball de cudart extrai numa subpasta com o nome do build; apontar o
    LD_LIBRARY_PATH para a raiz não resolve.
    """
    if not root or not os.path.isdir(root):
        return []
    achados = []
    for base, _dirs, files in os.walk(root):
        if any(f.startswith("libcudart.so") for f in files):
            achados.append(base)
    return achados


def server_env(bindir, runtime_dir=None):
    """LD_LIBRARY_PATH com as libs vizinhas, o runtime e o driver."""
    partes = [bindir]
    partes += runtime_lib_dirs(runtime_dir) or ([runtime_dir] if runtime_dir else [])
    partes += _nvidia_lib_dirs()
    atual = os.environ.get("LD_LIBRARY_PATH")
    if atual:
        partes.append(atual)
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.pathsep.join(dict.fromkeys(partes))
    return env


def missing_libs(bindir, env=None):
    """Libs faltando no lançador E nos plugins .so.

    `llama-server` é só um lançador: o CUDA fica em `libggml-cuda.so`, que é
    carregado com dlopen. Olhar só o lançador diz "tudo ok" com o CUDA
    quebrado (medido na L4 em 2026-12-14).
    """
    env = env or server_env(bindir)
    alvos = ["llama-server"] + [n for n in _ls(bindir) if n.endswith(".so")]
    faltando = []
    for nome in dict.fromkeys(alvos):
        caminho = os.path.join(bindir, nome)
        if not os.path.isfile(caminho):
            continue
        p = subprocess.run(["ldd", caminho], text=True, capture_output=True,
                           env=env)
        for ln in p.stdout.splitlines():
            if "not found" in ln:
                faltando.append(ln.split("=>")[0].strip())
    return list(dict.fromkeys(faltando))


def validate(bindir, env=None):
    """Carrega e responde a --version."""
    if not bindir or not os.path.exists(os.path.join(bindir, "llama-server")):
        return False, "llama-server ausente"
    env = env or server_env(bindir)
    faltando = missing_libs(bindir, env)
    if faltando:
        return False, "libs faltando: " + ", ".join(faltando)
    try:
        p = subprocess.run([os.path.join(bindir, "llama-server"), "--version"],
                           capture_output=True, text=True, timeout=60, env=env)
    except Exception as e:
        return False, str(e)
    saida = (p.stdout or "") + (p.stderr or "")
    if "version:" not in saida:
        return False, f"--version falhou (rc={p.returncode}): {saida[:120]}"
    return True, saida.splitlines()[0]


def verify_gpu(bindir, env=None):
    """Confirma que o llama.cpp VÊ a GPU CUDA.

    Sem isto o servidor sobe em CPU em silêncio e fica 10x mais lento.
    """
    env = env or server_env(bindir)
    try:
        p = subprocess.run([os.path.join(bindir, "llama-server"),
                            "--list-devices"], capture_output=True, text=True,
                           timeout=120, env=env)
    except Exception as e:
        return False, f"--list-devices falhou: {e}"
    saida = (p.stdout or "") + (p.stderr or "")
    nomes = [ln.strip() for ln in saida.splitlines()
             if re.search(r"^\s*(CUDA|Vulkan|ROCm|Metal)\d", ln)]
    if not nomes:
        return False, ("nenhum dispositivo de GPU visível (fallback para CPU). "
                       f"Saída: {saida.strip()[:200]}")
    # Prefere NVIDIA: num notebook com iGPU o Vulkan0 é a Intel.
    escolhido = next((n for n in nomes if "NVIDIA" in n.upper()), nomes[0])
    return True, escolhido


# --------------------------------------------------------------------------- #
# Instalação
# --------------------------------------------------------------------------- #
def CUDA_RUNTIME_DIR(build_dir):
    return os.path.join(build_dir, "cuda-runtime")


def install_cudart(build_dir, tag=TAG, flavor="cuda-12.8", tar=None):
    """Põe o runtime CUDA ao lado do binário. Devolve o diretório."""
    destino = CUDA_RUNTIME_DIR(build_dir)
    if runtime_lib_dirs(destino):
        return destino
    nome = CUDART[flavor].format(tag=tag)
    pacote = tar or os.path.join("/tmp", nome)
    if not tar:
        download(asset_url(tag, nome), pacote)
    with tempfile.TemporaryDirectory(dir=build_dir) as tmp:
        src = _extract_to(pacote, tmp)
        _merge_into(src, destino)
    return destino


def _ls(path):
    try:
        return os.listdir(path)
    except OSError:
        return []


def install_engine(build_dir, tag=TAG, flavor=None, tar=None, cudart_tar=None,
                   allow_cudart=True):
    """Instala o llama.cpp pronto em <build_dir>/bin. Idempotente."""
    bindir = os.path.join(build_dir, "bin")
    os.makedirs(build_dir, exist_ok=True)
    if os.path.exists(os.path.join(bindir, "llama-server")):
        ok, msg = validate(bindir)
        if ok:
            print(f"[prebuilt] já instalado e válido: {bindir} ({msg})")
            return bindir
        print(f"[prebuilt] instalação inválida ({msg}); reinstalando")

    gpu = detect_gpu()
    flavor = flavor or pick_flavor(gpu)
    if gpu:
        print(f"[prebuilt] GPU: {gpu['name']} | cc {gpu.get('cc') or '?'} | "
              f"{gpu['family']} | build {flavor}", flush=True)

    pacote = tar or os.path.join("/tmp", FLAVORS[flavor].format(tag=tag))
    if not tar and not os.path.exists(pacote):
        download(asset_url(tag, FLAVORS[flavor].format(tag=tag)), pacote)

    with tempfile.TemporaryDirectory(dir=build_dir) as tmp:
        src = _extract_to(pacote, tmp)
        _merge_into(src, bindir)

    for nome in ("llama-server", "llama-cli", "llama"):
        p = os.path.join(bindir, nome)
        if os.path.exists(p):
            os.chmod(p, os.stat(p).st_mode | 0o111)

    ok, msg = validate(bindir)
    if not ok:
        faltando = missing_libs(bindir)
        precisa_cuda = flavor.startswith("cuda")
        so_cuda = faltando and all(n.startswith("libcudart")
                                   or n.startswith("libcublas")
                                   or n.startswith("libnccl") for n in faltando)
        if allow_cudart and precisa_cuda and so_cuda:
            print(f"[prebuilt] falta runtime CUDA ({', '.join(faltando)}); "
                  f"baixando o pacote oficial", flush=True)
            rt = install_cudart(build_dir, tag, flavor, cudart_tar)
            env = server_env(bindir, rt)
            ok, msg = validate(bindir, env)
            if not ok:
                raise RuntimeError(f"binário inválido mesmo com runtime: {msg}")
            print(f"[prebuilt] runtime CUDA em {rt}")
        else:
            raise RuntimeError(f"binário inválido depois de instalar: {msg}")

    try:
        with open(os.path.join(bindir, MARKER), "w", encoding="utf-8") as f:
            json.dump({"tag": tag, "flavor": flavor,
                       "cudart": os.path.isdir(CUDA_RUNTIME_DIR(build_dir))}, f)
    except OSError:
        pass
    print(f"[prebuilt] pronto: {bindir} ({msg})")
    return bindir


def _marker(build_dir):
    try:
        with open(os.path.join(build_dir, "bin", MARKER), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def status(build_dir):
    bindir = os.path.join(build_dir, "bin")
    rt = os.path.join(build_dir, "cuda-runtime")
    m = _marker(build_dir)
    d = {"build_dir": build_dir, "bindir": bindir,
         "runtime_dir": rt if os.path.isdir(rt) else None,
         "gpu": detect_gpu(),
         "flavor": m.get("flavor") or pick_flavor(),
         "tag": m.get("tag"),
         "installed": bool(m)}
    ok, msg = validate(bindir, server_env(bindir, d["runtime_dir"]))
    d["ok"] = ok
    d["detail"] = msg
    if ok:
        ok_gpu, msg_gpu = verify_gpu(bindir, server_env(bindir, d["runtime_dir"]))
        d["gpu_visible"] = ok_gpu
        d["gpu_detail"] = msg_gpu
    print(json.dumps(d, indent=2, ensure_ascii=False))
    return d


def main():
    ap = argparse.ArgumentParser(description="llama.cpp pronto, por GPU")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("engine", help="instala em <build>/bin")
    p.add_argument("--build", default="/content/llama.cpp/build")
    p.add_argument("--tag", default=TAG)
    p.add_argument("--flavor", default=None, choices=list(FLAVORS))
    p.add_argument("--tar", default=None)
    p.add_argument("--cudart-tar", default=None)
    p.add_argument("--no-cudart", action="store_true")

    p = sub.add_parser("check", help="valida a instalação")
    p.add_argument("--build", default="/content/llama.cpp/build")

    sub.add_parser("gpu", help="mostra a GPU e o build escolhido")

    a = ap.parse_args()
    try:
        if a.cmd == "engine":
            b = install_engine(a.build, a.tag, a.flavor, a.tar, a.cudart_tar,
                               not a.no_cudart)
            print(b)
        elif a.cmd == "check":
            d = status(a.build)
            return 0 if d["ok"] and d.get("gpu_visible") else 1
        else:
            print(json.dumps({"gpu": detect_gpu(), "flavor": pick_flavor()},
                             indent=2, ensure_ascii=False))
    except Exception as e:
        print(f"[prebuilt] erro: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
