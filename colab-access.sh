#!/usr/bin/env bash
# Encaminha as portas locais para o llama-server e o status do Colab via SSH
# (ProxyCommand do próprio colab CLI). Sem túnel público.
#
#   ./colab-access.sh [sessao] [porta_local] [porta_remota] [status_local] [status_remota]
#   ./colab-access.sh qwen4 18000 8000
#
# Modelo:  http://127.0.0.1:18000/v1
# Status:  http://127.0.0.1:18099/   (texto)  |  /json
#
# O runtime aceita só uma conexão SSH: por isso o status vai pelo mesmo forward.

set -euo pipefail

SESSION="${1:-qwen4}"
LOCAL_PORT="${2:-18000}"
REMOTE_PORT="${3:-8000}"
STATUS_LOCAL="${4:-18099}"
STATUS_REMOTE="${5:-8099}"
HOST_ALIAS="colab-${SESSION}"
CFG="$HOME/.ssh/config"

if ! command -v colab >/dev/null 2>&1; then
    echo "erro: comando 'colab' nao encontrado no PATH." >&2
    exit 1
fi
if ! command -v ssh >/dev/null 2>&1; then
    echo "erro: cliente 'ssh' nao encontrado no PATH." >&2
    exit 1
fi

KEY=""
for candidate in "$HOME/.ssh/id_ed25519" "$HOME/.ssh/id_ecdsa"; do
    if [ -f "$candidate" ]; then
        KEY="$candidate"
        break
    fi
done
if [ -z "$KEY" ]; then
    echo "erro: nenhuma chave ssh encontrada (~/.ssh/id_ed25519 ou id_ecdsa)." >&2
    echo "gere uma com: ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519" >&2
    exit 1
fi

mkdir -p "$HOME/.ssh"
touch "$CFG"
chmod 600 "$CFG"

if ! grep -qE "^Host[[:space:]]+${HOST_ALIAS}([[:space:]]|$)" "$CFG"; then
    cp "$CFG" "$CFG.bak.$(date +%s)"
    cat >> "$CFG" <<EOF

# colabctl: inicio (gerado por colab-access.sh)
Host ${HOST_ALIAS}
    HostName ${HOST_ALIAS}
    User root
    IdentityFile ${KEY}
    ProxyCommand colab ssh --proxy-mode -s ${SESSION} -i ${KEY}
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
    ServerAliveInterval 30
# colabctl: fim
EOF
    echo "[colab-access] host '${HOST_ALIAS}' adicionado em ${CFG}"
else
    echo "[colab-access] host '${HOST_ALIAS}' ja existe em ${CFG}"
fi

echo "[colab-access] encaminhando modelo 127.0.0.1:${LOCAL_PORT} -> VM 127.0.0.1:${REMOTE_PORT}"
echo "[colab-access] encaminhando status 127.0.0.1:${STATUS_LOCAL} -> VM 127.0.0.1:${STATUS_REMOTE}"
echo "[colab-access] baseURL: http://127.0.0.1:${LOCAL_PORT}/v1"
echo "[colab-access] status : http://127.0.0.1:${STATUS_LOCAL}/  (painel: ./colab-watch.sh)"
echo "[colab-access] Ctrl-C encerra o forward."
exec ssh -N \
    -o ExitOnForwardFailure=yes \
    -L "127.0.0.1:${LOCAL_PORT}:127.0.0.1:${REMOTE_PORT}" \
    -L "127.0.0.1:${STATUS_LOCAL}:127.0.0.1:${STATUS_REMOTE}" \
    "${HOST_ALIAS}"
