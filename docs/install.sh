#!/bin/sh
# Install Makker on macOS or Linux:
#
#   curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh
#
# It installs uv when there is none, installs Makker with it, and runs
# `makker setup`, which makes the machine ready and is the same for someone who
# installed by hand. Options go on to the setup:
#
#   curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh -s -- --yes --with jutuldarcy
#
# MAKKER_PACKAGE names what to install in place of the released package: a
# version (`makker==0.7.0`) or a checkout's folder.
set -eu

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv, which installs Makker and the Python it runs on."
    # Run by the desktop app it may find wget alone, as on a new Ubuntu.
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    else
        wget -qO- https://astral.sh/uv/install.sh | sh
    fi
    # Where its installer puts it, in the installer's own order.
    if [ -n "${UV_INSTALL_DIR:-}" ]; then
        uv_bin="$UV_INSTALL_DIR"
    elif [ -n "${XDG_BIN_HOME:-}" ]; then
        uv_bin="$XDG_BIN_HOME"
    elif [ -n "${XDG_DATA_HOME:-}" ]; then
        uv_bin="$XDG_DATA_HOME/../bin"
    else
        uv_bin="$HOME/.local/bin"
    fi
    PATH="$uv_bin:$PATH"
fi

# On a Mac without Apple's developer tools, a call to one of them has macOS offer to
# install them all. uv makes two: it tries `python3`, and it adjusts the Python it
# unpacks, which can be left out.
if [ "$(uname)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then
    stand_in="$(mktemp -d)"
    ln -s /usr/bin/true "$stand_in/install_name_tool"
    PATH="$stand_in:$PATH"
    export UV_MANAGED_PYTHON=1
fi

# No release older than the first whose `makker setup` is the one run below.
# On a Python every dependency has wheels for: the newest one uv would pick
# can lack some, which then need a compiler to build.
uv tool install --upgrade --compile-bytecode --python ">=3.12,<3.15" \
    "${MAKKER_PACKAGE:-makker>=0.7}"
makker="$(uv tool dir --bin)/makker"
[ -z "${stand_in:-}" ] || rm -r "$stand_in"

# Piped into sh, the script is the standard input: the setup's questions are
# asked at the terminal, where there is one.
if [ -t 1 ] && (: </dev/tty) 2>/dev/null; then
    exec "$makker" setup "$@" </dev/tty
fi
exec "$makker" setup "$@"
