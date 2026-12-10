#!/bin/sh
# Install or update terminal-programs: small programs, each its own command, and one
# menu for all of them under a name you choose.
#
#   curl -fsSL https://raw.githubusercontent.com/LexingtonStanley/terminal-programs/main/install.sh | sh
#
# The programs go in ~/.local/share/terminal-programs (DEST=... for another folder),
# with their commands, and the menu, in ~/.local/bin (BIN=...). NAME=... names the
# menu without asking. Run from a clone (sh install.sh), it uses the clone itself, so
# what you change there is what runs.
set -eu

REPO="LexingtonStanley/terminal-programs"
DEST="${DEST:-$HOME/.local/share/terminal-programs}"
BIN="${BIN:-$HOME/.local/bin}"

say() { printf '%s\n' "$*"; }
fail() { say "terminal-programs install: $*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || fail "the programs need python3, which is not installed."

here=$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)
if [ -n "$here" ] && [ -f "$here/hub.py" ] && [ -d "$here/programs" ]; then
    DEST="$here"                      # a clone: use it where it is
elif command -v git >/dev/null 2>&1; then
    if [ -d "$DEST/.git" ]; then
        say "Updating $DEST"
        git -C "$DEST" pull --ff-only --quiet || fail "git could not update $DEST."
    else
        [ -e "$DEST" ] && fail "$DEST is there already and is not a clone; move it aside first."
        say "Downloading into $DEST"
        mkdir -p "$(dirname "$DEST")"
        git clone --quiet --depth 1 "https://github.com/$REPO.git" "$DEST" || fail "could not download the programs."
    fi
else
    say "Downloading into $DEST"
    url="https://codeload.github.com/$REPO/tar.gz/refs/heads/main"
    work=$(mktemp -d "${TMPDIR:-/tmp}/terminal-programs.XXXXXX")
    trap 'rm -rf "$work"' EXIT
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$url" -o "$work/source.tar.gz" || fail "could not download $url"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$work/source.tar.gz" "$url" || fail "could not download $url"
    else
        fail "downloading needs git, curl or wget, and none is installed."
    fi
    tar -xzf "$work/source.tar.gz" -C "$work" || fail "the download could not be unpacked."
    [ -f "$work/terminal-programs-main/hub.py" ] || fail "the download did not look like terminal-programs."
    mkdir -p "$(dirname "$DEST")"
    rm -rf "$DEST"
    mv "$work/terminal-programs-main" "$DEST"
fi

# The menu asks what to call itself (on the terminal, even through a pipe), then links
# itself and every program into BIN.
if [ -n "${NAME:-}" ]; then
    exec python3 "$DEST/hub.py" install --bin "$BIN" --name "$NAME"
fi
exec python3 "$DEST/hub.py" install --bin "$BIN"
