#!/usr/bin/env bash
set -euo pipefail

# PodMedia One-Line Installer for macOS & Linux
# Usage: curl -fsSL https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.sh | bash

INSTALL_DIR="${PODMEDIA_DIR:-$HOME/podmedia}"
REPO_URL="${PODMEDIA_REPO:-https://github.com/semudu/podmedia.git}"
OS_NAME="$(uname -s)"

echo "=================================================="
echo "  PodMedia - macOS & Linux Installer ($OS_NAME)"
echo "=================================================="

have_cmd() { command -v "$1" >/dev/null 2>&1; }

install_pkg() {
    local pkg="$1"
    if [ "$OS_NAME" = "Darwin" ]; then
        if have_cmd brew; then
            brew install "$pkg"
        else
            echo "[!] Homebrew not found. Install https://brew.sh or install '$pkg' manually." >&2
            return 1
        fi
    elif have_cmd apt-get; then
        sudo apt-get update -y && sudo apt-get install -y "$pkg"
    elif have_cmd dnf; then
        sudo dnf install -y "$pkg"
    elif have_cmd pacman; then
        sudo pacman -Sy --noconfirm "$pkg"
    else
        echo "[!] Unsupported package manager. Please install '$pkg' manually." >&2
        return 1
    fi
}

have_cmd git || install_pkg git
have_cmd python3 || install_pkg python3

if ! have_cmd podman && ! have_cmd docker; then
    echo "[+] Neither Podman nor Docker detected; attempting Podman installation..."
    install_pkg podman || true
fi

if have_cmd podman && [ "$OS_NAME" = "Darwin" ]; then
    podman machine list --format '{{.Running}}' 2>/dev/null | grep -q true || podman machine init 2>/dev/null || true
    podman machine start 2>/dev/null || true
elif have_cmd podman && [ "$OS_NAME" = "Linux" ]; then
    systemctl --user enable --now podman.socket 2>/dev/null || true
fi

if [ ! -d "$INSTALL_DIR/.git" ]; then
    echo "[+] Cloning PodMedia into $INSTALL_DIR..."
    git clone "$REPO_URL" "$INSTALL_DIR"
else
    echo "[i] Updating existing repository in $INSTALL_DIR..."
    git -C "$INSTALL_DIR" pull --ff-only || true
fi

cd "$INSTALL_DIR"
python3 setup.py

echo ""
echo "[+] Starting PodMedia UI (http://localhost:3000)..."
./scripts/start.sh
echo "[OK] Open http://localhost:3000 in your browser to finish the 5-step setup wizard."
