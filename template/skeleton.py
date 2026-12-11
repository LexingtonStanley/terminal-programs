#!/usr/bin/env python3
# terminal-programs: skeleton   (https://github.com/LexingtonStanley/terminal-programs)
"""skeleton - say in one line what it is for.

    skeleton             open the menu
    skeleton hello       say hello
    skeleton count       count the files in a folder
    skeleton help        show this help

Settings are kept in ~/.config/skeleton/.
"""
# Everything it needs is in this one file, Python's standard library only, so the file
# can be copied anywhere and run.

import os
import re
import select
import shutil
import sys
import termios

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
CONFIG = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "skeleton"
)


class Cancelled(Exception):
    """The user backed out of a question."""


# ---------------------------------------------------------------- talking to the user
#
# The same few helpers in every program: paint, complain, choose, confirm, ask, note.


def paint(text, *codes):
    """Colour `text` for a terminal; plain when the output is not a terminal."""
    return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m" if COLOUR else text


def complain(text):
    print(paint(text, 31), file=sys.stderr)


PENDING = b""  # keys that arrived together, waiting to be read one at a time
ARROWS = {b"\x1b[A": "up", b"\x1b[B": "down", b"\x1bOA": "up", b"\x1bOB": "down"}


def read_key(fd):
    """One key press: 'up', 'down', 'enter', 'esc', 'backspace', 'other', or the
    character typed."""
    global PENDING
    if not PENDING:
        PENDING = os.read(fd, 64)
    if PENDING == b"\x1b" and select.select([fd], [], [], 0.05)[0]:
        PENDING += os.read(fd, 64)  # an arrow: ESC and two more bytes at once
    for sequence, name in ARROWS.items():
        if PENDING.startswith(sequence):
            PENDING = PENDING[len(sequence):]
            return name
    if PENDING[:2] in (b"\x1b[", b"\x1bO"):  # some other key's sequence: skip it
        end = 2
        while end < len(PENDING) and not 0x40 <= PENDING[end] <= 0x7E:
            end += 1
        PENDING = PENDING[end + 1:]
        return "other"
    for size in (1, 2, 3, 4):  # one character, which in UTF-8 may take several bytes
        try:
            key = PENDING[:size].decode()
        except UnicodeDecodeError:
            continue
        PENDING = PENDING[size:]
        break
    else:
        key, PENDING = "", PENDING[1:]
    if key == "\x03":
        raise KeyboardInterrupt
    names = {"\r": "enter", "\n": "enter", "\x7f": "backspace", "\x1b": "esc"}
    return names.get(key, key or "other")


def fit(text):
    """`text` cut to one line of the terminal, … marking the cut. A menu line that
    wrapped would take two rows, and redrawing the menu would then start in the wrong
    place. Colour codes are kept and not counted."""
    room = shutil.get_terminal_size().columns - 1
    parts = re.split(r"(\x1b\[[0-9;?]*[A-Za-z])", text)
    if sum(len(part) for part in parts[::2]) <= room:
        return text
    kept, left = [], room - 1
    for at, part in enumerate(parts):
        kept.append(part if at % 2 else part[:max(left, 0)])
        left -= 0 if at % 2 else len(part)
    return "".join(kept) + "…" + ("\x1b[0m" if len(parts) > 1 else "")


def choose(heading, options, default=0, hotkeys=None):
    """Offer `options`, a list of (label, note) pairs, and return the index picked.
    Up and down move, Enter picks, Esc or q backs out (Cancelled), and `hotkeys`
    maps a typed character to an index, to pick in one key."""
    if not sys.stdin.isatty():
        raise Cancelled
    fd, out = sys.stdin.fileno(), sys.stdout
    saved = termios.tcgetattr(fd)
    quiet = list(saved)
    quiet[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
    index, first, shown = default, 0, 0
    width = max(len(label) for label, _ in options)
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, quiet)
        out.write("\x1b[?25l\x1b[?7l")  # hide the cursor, and cut long lines rather than wrap them
        while True:
            visible = min(len(options), max(1, shutil.get_terminal_size().lines - 2))
            first = min(max(first, index - visible + 1), index)
            out.write(f"\x1b[{shown}F\r" if shown else "")
            out.write("\x1b[K" + fit(paint(heading, 1)) + "\n")
            shown = 1
            for n in range(first, first + visible):
                label, note_text = options[n]
                if n == index:
                    line = paint(f"  > {label:<{width}}", 1, 36) + "   " + paint(note_text, 2)
                else:
                    line = f"    {label:<{width}}   " + paint(note_text, 2)
                out.write("\x1b[K" + fit(line) + "\n")
                shown += 1
            out.flush()
            key = read_key(fd)
            if key == "enter":
                return index
            if key in ("esc", "q"):
                raise Cancelled
            if key == "up":
                index = (index - 1) % len(options)
            elif key == "down":
                index = (index + 1) % len(options)
            elif hotkeys and key in hotkeys:
                return hotkeys[key]
    finally:
        if shown:  # rub the menu out, leaving the cursor where it started
            out.write(f"\x1b[{shown}F\r" + "\x1b[K\n" * shown + f"\x1b[{shown}A\r")
        out.write("\x1b[?7h\x1b[?25h")
        out.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def confirm(heading, default=True):
    """A yes or no question: y, n, or the arrow keys and Enter."""
    picked = choose(heading, [("Yes", ""), ("No", "")], 0 if default else 1, {"y": 0, "n": 1})
    return picked == 0


def ask(question, default=None):
    """Ask for one line; Enter on its own accepts `default`."""
    hint = paint(f" [{default}]", 2) if default else ""
    while True:
        try:
            answer = input(paint(question, 36) + hint + " ").strip()
        except EOFError:
            raise Cancelled from None
        if answer or default is not None:
            return answer or default


def note(heading, *answers):
    """A record of an answer, such as 'Folder: /home/me'; several go one to a line."""
    print(f"{paint(heading + ':', 2)} " + ("\n" + " " * (len(heading) + 2)).join(answers))


# ---------------------------------------------------------------- what it does
#
# Each command is a function taking the words after it. Every entry in the menu is a
# command too, so whatever you can pick you can also type, and program.json lists the
# same commands for the menu that holds all the programs.


def cmd_hello(_):
    print("Hello.")
    return 0


def cmd_count(args):
    folder = os.path.expanduser(args[0]) if args else None
    if folder is None:
        folder = os.path.expanduser(ask("Which folder?", default="."))
    if not os.path.isdir(folder):
        complain(f"There is no folder called {folder}.")
        return 1
    note("Folder", os.path.abspath(folder))
    print(f"{len(os.listdir(folder))} things in it.")
    return 0


def cmd_help(_):
    print(__doc__.strip())
    return 0


# The menu, in order: command word, label, note.
COMMANDS = [
    ("hello", "Say hello", "skeleton hello", cmd_hello),
    ("count", "Count the files in a folder", "skeleton count", cmd_count),
    ("help", "Help", "skeleton help", cmd_help),
]


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        return cmd_help([])
    commands = {word: run for word, _, _, run in COMMANDS}
    if argv:
        if argv[0] not in commands:
            complain(f"skeleton: no command called '{argv[0]}' (see `skeleton help`)")
            return 2
        return commands[argv[0]](argv[1:])
    if not sys.stdin.isatty():
        return cmd_help([])
    picked = choose("skeleton", [(label, how) for _, label, how, _ in COMMANDS])
    return COMMANDS[picked][3]([])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
