#!/usr/bin/env bash
# Atalho para rodar o backend no Colab.
#
#   bash run.sh list                 lista ambientes e modelos
#   bash run.sh l4                   L4 com o modelo padrão
#   bash run.sh l4 qwen3-4b          L4 com outro modelo
#   bash run.sh g4 gpt-oss-120b      G4 com gpt-oss-120b
#   bash run.sh t4 qwen3-4b --max-model-len 8192
#
# Todo argumento extra vai para o colab_backend.py.

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"

if [ $# -eq 0 ] || [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    cat <<'EOF'
Uso: bash run.sh <ambiente> [modelo] [opções]

  bash run.sh list                 lista ambientes e modelos
  bash run.sh l4                   L4 com o modelo padrão
  bash run.sh l4 qwen3-4b          L4 com outro modelo
  bash run.sh g4 gpt-oss-120b      G4 com gpt-oss-120b
  bash run.sh t4 qwen3-4b --max-model-len 8192

Opções extra vão para o colab_backend.py (--tunnel, --api-key, --model-id).
EOF
    exit 0
fi

case "$1" in
    list) shift; exec "$PY" "$DIR/colab_backend.py" --list "$@" ;;
    t4|l4|g4)
        ENV="$1"; shift
        # O segundo argumento só é modelo se não começar com "-".
        if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then
            MODEL="$1"; shift
            exec "$PY" "$DIR/colab_backend.py" --env "$ENV" --model "$MODEL" "$@"
        fi
        exec "$PY" "$DIR/colab_backend.py" --env "$ENV" "$@"
        ;;
    *)
        exec "$PY" "$DIR/colab_backend.py" "$@"
        ;;
esac
