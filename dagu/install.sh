#!/usr/bin/env bash
# Instala os DAGs do Qwen4 no diretório do Dagu (symlink por padrão).
#
#   ./dagu/install.sh            # symlink (edita no repo e vale na hora)
#   ./dagu/install.sh --copy     # copia os YAMLs
#   DAGU_DAGS_DIR=/outro ./dagu/install.sh

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${DAGU_DAGS_DIR:-$HOME/.config/dagu/dags}"
MODE="symlink"

for arg in "$@"; do
    case "$arg" in
        --copy) MODE="copy" ;;
        -h|--help)
            echo "uso: $0 [--copy]"
            echo "  --copy  copia em vez de criar symlinks"
            exit 0
            ;;
        *)
            echo "argumento desconhecido: $arg" >&2
            exit 2
            ;;
    esac
done

ensure_symlinks_enabled() {
    local cfg="$HOME/.config/dagu/config.yaml"
    mkdir -p "$(dirname "$cfg")"
    if [ -f "$cfg" ] && grep -qE '^[[:space:]]*symlinks:[[:space:]]*true' "$cfg"; then
        return 0
    fi
    if [ -f "$cfg" ] && grep -qE '^[[:space:]]*dag_discovery:' "$cfg"; then
        echo "aviso: habilite manualmente 'symlinks: true' em dag_discovery de $cfg" >&2
        return 1
    fi
    printf '\ndag_discovery:\n  symlinks: true\n' >>"$cfg"
    echo "config: dag_discovery.symlinks=true em $cfg"
}

ensure_queue() {
    local cfg="$HOME/.config/dagu/config.yaml"
    mkdir -p "$(dirname "$cfg")"
    if [ -f "$cfg" ] && grep -qE '^[[:space:]]*name:[[:space:]]*qwen4' "$cfg"; then
        return 0
    fi
    if [ -f "$cfg" ] && grep -qE '^[[:space:]]*queues:' "$cfg"; then
        echo "aviso: adicione a fila qwen4 (max_concurrency: 1) em queues de $cfg" >&2
        return 1
    fi
    printf '\nqueues:\n  enabled: true\n  config:\n    - name: qwen4\n      max_concurrency: 1\n' >>"$cfg"
    echo "config: fila qwen4 (max_concurrency=1) em $cfg"
}

mkdir -p "$DEST"
if [ "$MODE" = "symlink" ]; then
    ensure_symlinks_enabled || true
fi
ensure_queue || true
shopt -s nullglob
files=("$HERE"/qwen4-*.yaml)
if [ ${#files[@]} -eq 0 ]; then
    echo "nenhum qwen4-*.yaml em $HERE" >&2
    exit 1
fi

for src in "${files[@]}"; do
    base="$(basename "$src")"
    if [ "$MODE" = "symlink" ]; then
        ln -sfn "$src" "$DEST/$base"
        echo "symlink: $DEST/$base -> $src"
    else
        install -m 0644 "$src" "$DEST/$base"
        echo "copiado: $DEST/$base"
    fi
done

DAGU_BIN="$(command -v dagu 2>/dev/null || true)"
if [ -z "$DAGU_BIN" ] && [ -x "$HOME/.local/bin/dagu" ]; then
    DAGU_BIN="$HOME/.local/bin/dagu"
fi
if [ -n "$DAGU_BIN" ]; then
    for f in "$DEST"/qwen4-*.yaml; do
        "$DAGU_BIN" validate "$f" >/dev/null
    done
    echo "dagu validate: OK"
    if "$DAGU_BIN" ls 2>/dev/null | grep -qx 'qwen4-up'; then
        echo "dagu discovery: qwen4-up visível"
    else
        echo "aviso: qwen4-up não apareceu em 'dagu ls'; rode dagu ls para ver o motivo" >&2
    fi
else
    echo "aviso: dagu não encontrado; valide manualmente depois" >&2
fi

echo
echo "Próximos passos:"
echo "  dagu start-all          # UI + scheduler (ou use dagu/dagu.service)"
echo "  dagu start qwen4-up"
echo "  dagu start qwen4-status"
echo "  dagu start qwen4-down"
