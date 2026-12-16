# Sourced by bin/uv: keeps Python, uv's cache and the virtual environment inside .toolchain/
# (as chereveco's ADR 0001 does for ESP-IDF), so nothing is written under $HOME.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export UV_PYTHON_INSTALL_DIR="$ROOT/.toolchain/python"
export UV_CACHE_DIR="$ROOT/.toolchain/uv-cache"
export UV_PROJECT_ENVIRONMENT="$ROOT/.toolchain/venv"
export UV_PYTHON_PREFERENCE=only-managed
export XDG_CACHE_HOME="$ROOT/.toolchain/cache"
export PYTHONDONTWRITEBYTECODE=1
