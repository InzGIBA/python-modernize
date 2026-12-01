#!/bin/sh
set -eu

# Installs the latest `python-modernize` release from PyPI into an isolated tool environment.
# Prefers `uv tool` (no project venv needed), falls back to `pipx`, then `pip install --user`.
# Override the version with VERSION=0.1.0 and the binary directory with INSTALL_DIR.

BIN_NAME="python-modernize"
VERSION="${VERSION:-}"
INSTALL_DIR="${INSTALL_DIR:-}"

need_cmd() {
    if ! command -v "$1" >/dev/null 2>&1; then
        printf 'error: required command "%s" not found in PATH\n' "$1" >&2
        exit 1
    fi
}

pkg_spec() {
    if [ -n "${VERSION}" ]; then
        case "${VERSION}" in
            v*) printf '%s==%s' "${BIN_NAME}" "${VERSION#v}" ;;
            *) printf '%s==%s' "${BIN_NAME}" "${VERSION}" ;;
        esac
    else
        printf '%s' "${BIN_NAME}"
    fi
}

if command -v uv >/dev/null 2>&1; then
    printf 'Installing %s with uv tool ...\n' "${BIN_NAME}"
    if [ -n "${INSTALL_DIR}" ]; then
        UV_TOOL_BIN_DIR="${INSTALL_DIR}" uv tool install --python 3.12 "$(pkg_spec)"
    else
        uv tool install --python 3.12 "$(pkg_spec)"
    fi
    exit 0
fi

if command -v pipx >/dev/null 2>&1; then
    printf 'Installing %s with pipx ...\n' "${BIN_NAME}"
    pipx install --python 3.12 "$(pkg_spec)"
    exit 0
fi

need_cmd python3
printf 'Installing %s with pip --user ...\n' "${BIN_NAME}"
python3 -m pip install --user "$(pkg_spec)"
printf 'Note: make sure the user scripts directory is on your PATH to run `%s`.\n' "${BIN_NAME}"
