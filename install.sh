#!/bin/sh
# Install or update copyto:
#
#   curl -fsSL https://raw.githubusercontent.com/LexingtonStanley/copyto/main/install.sh | sh
#
# It goes in ~/.local/bin, or in the folder named by BIN:
#
#   curl -fsSL .../install.sh | BIN=/usr/local/bin sh
set -eu

BIN="${BIN:-$HOME/.local/bin}"
URL="https://raw.githubusercontent.com/LexingtonStanley/copyto/main/copyto.py"
TARGET="$BIN/copyto"

say() { printf '%s\n' "$*"; }
fail() { say "copyto install: $*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || fail "copyto needs python3, which is not installed."

# A link here is most likely a copy being worked on; replacing it would lose that.
if [ -L "$TARGET" ] && [ -z "${FORCE:-}" ]; then
    fail "$TARGET is a link to $(readlink "$TARGET"), so it was left alone. Run with FORCE=1 to replace it."
fi

mkdir -p "$BIN"
TEMPORARY="$(mktemp "$BIN/.copyto.XXXXXX")"
trap 'rm -f "$TEMPORARY"' EXIT
if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$URL" -o "$TEMPORARY" || fail "could not download $URL"
elif command -v wget >/dev/null 2>&1; then
    wget -qO "$TEMPORARY" "$URL" || fail "could not download $URL"
else
    fail "downloading needs curl or wget, and neither is installed."
fi
head -n 1 "$TEMPORARY" | grep -q python3 || fail "$URL did not look like copyto."
chmod 755 "$TEMPORARY"
mv -f "$TEMPORARY" "$TARGET"
trap - EXIT

say "Installed copyto in $TARGET."
command -v scp >/dev/null 2>&1 || say "Copying to other machines needs scp too (on Ubuntu: sudo apt install openssh-client)."
command -v yazi >/dev/null 2>&1 || say "Optional: install yazi (https://yazi-rs.github.io) to pick paths instead of typing them."
case ":$PATH:" in
    *":$BIN:"*) say "Run: copyto" ;;
    *) say "$BIN is not on your PATH yet. Add it, for example: echo 'export PATH=\"$BIN:\$PATH\"' >> ~/.bashrc" ;;
esac
