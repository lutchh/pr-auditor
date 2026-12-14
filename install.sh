#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN=""
for candidate in "${PYTHON:-}" python3 python; do
    if [[ -n "$candidate" ]] && command -v "$candidate" >/dev/null 2>&1; then
        PYTHON_BIN="$candidate"
        break
    fi
done

if [[ -z "$PYTHON_BIN" ]]; then
    echo "Error: Python 3.10 or newer is required." >&2
    exit 1
fi

if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
    echo "Error: Python 3.10 or newer is required." >&2
    exit 1
fi

PACKAGE_SOURCE="${PR_AUDITOR_PACKAGE:-}"
if [[ -z "$PACKAGE_SOURCE" ]]; then
    SCRIPT_DIR=""
    if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
        SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
    fi

    if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/pyproject.toml" ]]; then
        PACKAGE_SOURCE="$SCRIPT_DIR"
    elif [[ -f "$PWD/pyproject.toml" && -f "$PWD/src/main.py" ]] &&
        grep -F 'name = "pr-auditor"' "$PWD/pyproject.toml" >/dev/null; then
        PACKAGE_SOURCE="$PWD"
    else
        echo "Error: No local project was found. Set PR_AUDITOR_PACKAGE to a trusted source archive URL." >&2
        echo "Example: https://github.com/lutchh/pr-auditor/archive/refs/heads/main.zip" >&2
        exit 1
    fi
fi

if command -v pipx >/dev/null 2>&1; then
    pipx install --force "$PACKAGE_SOURCE"
    pipx ensurepath
    export PATH="$HOME/.local/bin:$PATH"
    echo "PR Auditor was installed with pipx. Restart your shell if the command is not on PATH."
    exit 0
fi

INSTALL_DIR="$HOME/.pr-auditor"
VENV_DIR="$INSTALL_DIR/venv"
BIN_DIR="$HOME/.local/bin"

"$PYTHON_BIN" -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install "$PACKAGE_SOURCE"

mkdir -p "$BIN_DIR"
ln -sf "$VENV_DIR/bin/pr-auditor" "$BIN_DIR/pr-auditor"
export PATH="$BIN_DIR:$PATH"

PROFILE_FILE="$HOME/.profile"
PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'
touch "$PROFILE_FILE"
if ! grep -Fqx "$PATH_LINE" "$PROFILE_FILE"; then
    printf '\n%s\n' "$PATH_LINE" >> "$PROFILE_FILE"
fi

"$BIN_DIR/pr-auditor" --help >/dev/null

echo "PR Auditor was installed in $VENV_DIR."
echo "Restart your shell or run: export PATH=\"$BIN_DIR:\$PATH\""
