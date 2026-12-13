#!/usr/bin/env python3
"""
Backend OpenAI-compatível para o opencode, rodando no Google Colab.

Sobe um modelo no vLLM, espera o servidor ficar pronto, abre um túnel e imprime
o bloco de configuração do opencode.

Ambientes e modelos ficam em presets.json, ao lado deste arquivo.

    python colab_backend.py --list
    python colab_backend.py --env t4
    python colab_backend.py --env l4 --model qwen3-coder-30b-awq
    python colab_backend.py --env g4 --model gpt-oss-120b
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("COLAB_PRESETS", os.path.join(HERE, "presets.json"))

PORT = 8000
LOG = "/tmp/vllm.log"
CF_LOG = "/tmp/cloudflared.log"

# Nomes antigos, para não quebrar comandos já salvos.
ALIASES = {
    "t4-fast": ("t4", "qwen3-4b"),
    "t4-coder": ("t4", "qwen2.5-coder-7b-awq"),
    "l4-coder": ("l4", "qwen3-coder-30b-awq"),
    "g4-coder": ("g4", "qwen3-coder-30b"),
    "g4-big": ("g4", "gpt-oss-120b"),
}


def sh(cmd, check=True):
    return subprocess.run(
        cmd, shell=True, check=check, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    ).stdout


def gpu_name():
    out = sh("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader",
             check=False).strip()
    return out


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def detect_env(cfg, name):
    low = name.lower()
    for key, env in cfg["envs"].items():
        if env["gpu_pattern"].lower() in low:
            return key
    return None


def show_list(cfg):
    print("Ambientes:")
    print(f"  {'nome':<4} {'GPU':<20} {'VRAM':>5} {'CU/h':>5}  modelo padrão")
    for key, env in cfg["envs"].items():
        print(f"  {key:<4} {env['label']:<20} {env['vram_gb']:>4}G "
              f"{env['cu_per_hour']:>5}  {env['default_model']}")
    print()
    print("Modelos:")
    print(f"  {'nome':<24} {'VRAM':>5} {'ctx':>7} {'precisão':<9} modelo")
    for key, m in cfg["models"].items():
        print(f"  {key:<24} {m['vram_gb']:>4}G {m['ctx']:>7} "
              f"{m['quant']:<9} {m['id']}")
    print()
    print("Uso: python colab_backend.py --env l4 --model qwen3-coder-30b-awq")


def fits(env, model):
    return model["vram_gb"] <= env["vram_gb"]


def choose(env_key, model_key, cfg):
    env = cfg["envs"][env_key]
    if model_key is None:
        model_key = env["default_model"]
    if model_key not in cfg["models"]:
        print(f"Modelo '{model_key}' não existe. Opções: {', '.join(cfg['models'])}")
        sys.exit(2)
    return env, model_key, dict(cfg["models"][model_key])


def ensure_vllm():
    try:
        import vllm  # noqa: F401
        version = sh("python -c 'import vllm;print(vllm.__version__)'").strip()
        print("vLLM já instalado:", version)
        return
    except ImportError:
        pass
    print("Instalando vLLM (pode levar alguns minutos)...")
    try:
        sh("pip install -q --upgrade pip")
        sh("pip install -q vllm")
    except subprocess.CalledProcessError as e:
        print("Falha ao instalar o vLLM:")
        print((e.output or "").strip()[-2000:])
        sys.exit(1)
    print("vLLM instalado.")


def build_cmd(args, model, env, name):
    ctx = args.max_model_len or min(model["ctx"], env["max_ctx"])
    gpu_mem = args.gpu_mem or (0.90 if env["vram_gb"] <= 24 else 0.92)

    cmd = [
        "vllm", "serve", args.model_id or model["id"],
        "--host", "127.0.0.1",
        "--port", str(PORT),
        "--served-model-name", args.served_name or name,
        "--dtype", model["dtype"],
        "--max-model-len", str(ctx),
        "--gpu-memory-utilization", str(gpu_mem),
        "--disable-log-requests",
    ]
    if model.get("quant") in ("awq", "gptq", "fp8"):
        cmd += ["--quantization", model["quant"]]
    if args.api_key:
        cmd += ["--api-key", args.api_key]
    if model["parser"] != "none":
        cmd += ["--enable-auto-tool-choice", "--tool-call-parser", model["parser"]]
    if args.extra:
        cmd += args.extra.split()
    return cmd, ctx


def tail(path, n=40):
    try:
        with open(path, "r", errors="ignore") as f:
            return "".join(f.readlines()[-n:])
    except FileNotFoundError:
        return "(log vazio)"


def wait_ready(proc, timeout=1800):
    url = f"http://127.0.0.1:{PORT}/v1/models"
    start = time.time()
    while time.time() - start < timeout:
        if proc.poll() is not None:
            print("\nServidor morreu. Últimas linhas do log:")
            print(tail(LOG))
            sys.exit(1)
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200:
                    print(f"Servidor pronto em {int(time.time() - start)}s.")
                    return
        except Exception:
            pass
        time.sleep(5)
    print("Timeout esperando o servidor. Veja /tmp/vllm.log")
    sys.exit(1)


def start_cloudflared():
    if not shutil.which("cloudflared"):
        print("Baixando cloudflared...")
        sh("wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/"
           "cloudflared-linux-amd64 -O /usr/local/bin/cloudflared")
        sh("chmod +x /usr/local/bin/cloudflared")
    with open(CF_LOG, "w") as f:
        cf = subprocess.Popen(
            ["cloudflared", "tunnel", "--url", f"http://127.0.0.1:{PORT}",
             "--no-autoupdate"], stdout=f, stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            text = open(CF_LOG, errors="ignore").read()
        except FileNotFoundError:
            text = ""
        m = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", text)
        if m:
            return cf, m.group(0)
        time.sleep(2)
    print("Não achei a URL do túnel. Veja", CF_LOG)
    sys.exit(1)


def print_opencode(url, args, model, env, ctx, name):
    base = url.rstrip("/") + "/v1"
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            "colab": {
                "npm": "@ai-sdk/openai-compatible",
                "name": env["label"],
                "options": {"baseURL": base, "apiKey": args.api_key or "sk-local"},
                "models": {
                    name: {
                        "name": model["id"].split("/")[-1],
                        "limit": {"context": ctx, "output": min(8192, ctx // 2)},
                    }
                },
            }
        },
        "model": f"colab/{name}",
    }
    print("\n" + "=" * 70)
    print("OPENCODE - cole em ~/.config/opencode/opencode.json:")
    print("=" * 70)
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    print("=" * 70)
    print("Base URL :", base)
    print("Modelo   :", name)
    print("API key  :", args.api_key or "sk-local")
    print("Teste    : opencode run 'liste os arquivos deste projeto'")
    print("=" * 70 + "\n")


def main():
    ap = argparse.ArgumentParser(
        description="Servidor vLLM para o opencode no Colab",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Exemplos:\n"
               "  python colab_backend.py --list\n"
               "  python colab_backend.py --env t4\n"
               "  python colab_backend.py --env l4 --model qwen3-coder-30b-awq\n"
               "  python colab_backend.py --env g4 --model gpt-oss-120b\n"
               "  python colab_backend.py --preset t4-fast")
    ap.add_argument("--env", choices=["t4", "l4", "g4"], help="Ambiente/GPU")
    ap.add_argument("--model", help="Nome do modelo em presets.json")
    ap.add_argument("--preset", help="Nome antigo, ex: t4-fast")
    ap.add_argument("--model-id", help="ID do Hugging Face, sobrescreve o registro")
    ap.add_argument("--served-name", help="Nome do modelo na API")
    ap.add_argument("--max-model-len", type=int, help="Sobrescreve o contexto")
    ap.add_argument("--gpu-mem", type=float, help="Sobrescreve o uso de VRAM (0-1)")
    ap.add_argument("--api-key", default="sk-colab", help="Chave exigida pela API")
    ap.add_argument("--tunnel", default="cloudflared",
                    choices=["cloudflared", "none"])
    ap.add_argument("--extra", default="", help="Flags extras para o vllm serve")
    ap.add_argument("--list", action="store_true", help="Lista ambientes e modelos")
    ap.add_argument("--dry-run", action="store_true",
                    help="Mostra o comando e a config, sem instalar nem subir")
    args = ap.parse_args()

    cfg = load_config(CONFIG)
    if args.list:
        show_list(cfg)
        return

    env_key = args.env
    model_key = args.model
    if args.preset:
        if args.preset not in ALIASES:
            print(f"Preset '{args.preset}' não existe. Use --env e --model.")
            sys.exit(2)
        env_key, model_key = ALIASES[args.preset]

    detected = gpu_name()
    real_env = detect_env(cfg, detected)
    if env_key is None:
        if real_env is None:
            print("Não reconheci a GPU. Passe --env t4, l4 ou g4.")
            print("GPU:", detected or "(nenhuma)")
            sys.exit(2)
        env_key = real_env
        print(f"GPU detectada: {detected.split(',')[0]}. Usando ambiente {env_key}.")

    env, name, model = choose(env_key, model_key, cfg)

    if real_env and real_env != env_key:
        print(f"Aviso: você pediu {env_key}, mas a GPU é {env['label']}.")
    elif real_env is None and detected:
        print(f"Aviso: {detected.split(',')[0]} não é T4, L4 nem G4. "
              "A config supõe " + env["label"] + ".")
    if not fits(env, model):
        print(f"Modelo {name} precisa de ~{model['vram_gb']} GB e o ambiente "
              f"{env_key} tem {env['vram_gb']} GB.")
        option = ", ".join(k for k, m in cfg["models"].items() if fits(env, m))
        print("Modelos que cabem aqui:", option)
        sys.exit(2)

    print(f"Ambiente: {env['label']} | Modelo: {name} | {model['note']}")
    print(f"GPU: {detected or '(nenhuma)'} | custo ~{env['cu_per_hour']} CU/h\n")

    cmd, ctx = build_cmd(args, model, env, name)
    print("Comando:", " ".join(cmd), "\n")

    if args.dry_run:
        print_opencode("http://127.0.0.1:" + str(PORT), args, model, env, ctx,
                       args.served_name or name)
        return

    ensure_vllm()

    log = open(LOG, "w")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, text=True)
    wait_ready(proc)

    url = f"http://127.0.0.1:{PORT}"
    cf = None
    if args.tunnel == "cloudflared":
        cf, url = start_cloudflared()
        print("Túnel público:", url)
        print("Aviso: o link é público. A API key protege o /v1.")
        print("Aviso: publicar serviço do runtime vai contra os termos do Colab.")
        print("Use só para você mesmo.\n")
    else:
        print("Sem túnel. Na sua máquina rode:")
        print(f"  ssh -N -L 127.0.0.1:18000:127.0.0.1:{PORT} root@<seu-host-colab>")
        url = "http://127.0.0.1:18000"

    print_opencode(url, args, model, env, ctx, args.served_name or name)
    print("Servidor rodando. Pare esta célula para terminar.\n")

    def stop(*_):
        print("\nEncerrando...")
        for p in (cf, proc):
            if p and p.poll() is None:
                p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    try:
        while proc.poll() is None:
            time.sleep(5)
    except KeyboardInterrupt:
        stop()


if __name__ == "__main__":
    main()
