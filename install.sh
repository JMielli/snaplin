#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SKIP_DEPS=0
for arg in "$@"; do
    if [ "${arg}" = "--skip-deps" ]; then
        SKIP_DEPS=1
    fi
done

if ! command -v python3 >/dev/null 2>&1; then
    if [ "${SKIP_DEPS}" -eq 0 ]; then
        echo "Python 3 não encontrado. Tentando instalar python3..."
        if command -v apt-get >/dev/null 2>&1; then
            sudo sh -c "apt-get update && apt-get install -y python3"
        elif command -v dnf >/dev/null 2>&1; then
            sudo dnf install -y python3
        elif command -v pacman >/dev/null 2>&1; then
            sudo pacman -S --needed --noconfirm python
        elif command -v zypper >/dev/null 2>&1; then
            sudo zypper --non-interactive install python3
        else
            echo "Erro: instale Python 3 antes de executar o instalador." >&2
            exit 1
        fi
    else
        echo "Erro: python3 é obrigatório." >&2
        exit 1
    fi
fi

if [ "${SKIP_DEPS}" -eq 0 ]; then
    python3 "${ROOT_DIR}/snaplin/deps.py" --install
fi

exec python3 "${ROOT_DIR}/snaplin/installer_ui.py" "${ROOT_DIR}" "$@"
