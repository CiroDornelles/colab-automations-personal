#!/usr/bin/env bash
# Painel de status em tempo real via port-forward (colab-access.sh).
#
#   ./colab-watch.sh [porta_status] [intervalo_s]
#   ./colab-watch.sh 18099 3
#
# Requer ./colab-access.sh rodando em outra janela.

set -euo pipefail

PORT="${1:-18099}"
INTERVAL="${2:-3}"
URL="http://127.0.0.1:${PORT}/"

while true; do
    body="$(curl -s -m 3 "$URL" || true)"
    printf '\033[H\033[2J'
    if [ -z "$body" ]; then
        echo "colab-watch: sem resposta em $URL"
        echo "o forward esta aberto? rode ./colab-access.sh em outra janela."
    else
        printf '%s\n' "$body"
    fi
    echo "(atualizando a cada ${INTERVAL}s — Ctrl-C para sair)"
    sleep "$INTERVAL"
done
