#!/usr/bin/env python3
# terminal-programs: notes   (https://github.com/LexingtonStanley/terminal-programs)
"""notes - write down and find quick notes, one file a day.

    notes                open the menu
    notes add <text>     write a note (notes add on its own asks for it)
    notes today          read today's notes
    notes day [<date>]   read one day's notes (pick a day when none is given)
    notes search <word>  find a word in your notes
    notes list           the days you wrote notes
    notes edit [<date>]  open a day in your text editor
    notes help           show this help

Notes are kept in ~/.local/share/notes/, one file a day, named after the day
(2026-12-10.md). Each note is a line: the time, then what you wrote.
"""
# Everything it needs is in this one file, Python's standard library only, so the file
# can be copied anywhere and run.

import os
import re
import select
import shlex
import shutil
import sys
import termios
from datetime import date, datetime, timedelta

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
NOTES_DIR = os.path.join(
    os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "notes"
)


class Cancelled(Exception):
    """The user backed out of a question."""


# ---------------------------------------------------------------- talking to the user
#
# The same few helpers in every program: paint, complain, choose, ask.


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


# ---------------------------------------------------------------- the notes
#
# Notes live in one file a day, named after the day (2026-12-10.md). A note is one
# line: the time it was written, then what was written. Writing only ever adds a line;
# nothing is deleted or written over unless you edit the file yourself.


def today_str():
    return date.today().isoformat()


def day_file(day):
    return os.path.join(NOTES_DIR, day + ".md")


def resolve_day(word):
    """The day `word` names, as YYYY-MM-DD, or None when it does not name one."""
    if word == "today":
        return today_str()
    if word == "yesterday":
        return (date.today() - timedelta(days=1)).isoformat()
    try:
        return datetime.strptime(word, "%Y-%m-%d").date().isoformat()  # 2026-1-5 too
    except ValueError:
        return None


def read_day(day):
    """A day's notes, as its text, or '' when there is no file for it."""
    try:
        with open(day_file(day), encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return ""


def count_notes(day):
    return sum(1 for line in read_day(day).splitlines() if line.strip())


def list_days():
    """Every day with a note file, newest first, as (day, number of notes)."""
    days = []
    if os.path.isdir(NOTES_DIR):
        for name in os.listdir(NOTES_DIR):
            if name.endswith(".md"):
                day = resolve_day(name[:-3])
                if day:
                    days.append((day, count_notes(day)))
    days.sort(reverse=True)
    return days


def write_note(day, text):
    """Add `text` as a new line at the end of `day`'s file, with the time in front."""
    os.makedirs(NOTES_DIR, exist_ok=True)
    previous = read_day(day)
    prefix = "" if not previous or previous.endswith("\n") else "\n"
    with open(day_file(day), "a", encoding="utf-8") as file:
        file.write(f"{prefix}{datetime.now():%H:%M}  {text}\n")


def show_day(day):
    """Print a day's notes; say when it has none."""
    text = read_day(day).rstrip()
    if not text:
        print(f"No notes on {day}.")
    else:
        print(text)


def no_notes_help():
    return 'Write one with `notes add`, or `notes add "buy milk"`.'


# ---------------------------------------------------------------- what it does
#
# Each command is a function taking the words after it. Every entry in the menu is a
# command too, so whatever you can pick you can also type, and program.json lists the
# same commands for the menu that holds all the programs.


def cmd_add(args):
    text = " ".join(args) if args else None
    if text is None and not sys.stdin.isatty():  # piped: take the note from stdin
        piped = sys.stdin.read().strip()
        text = piped or None
    if text is None:
        if not sys.stdin.isatty():
            complain('notes add needs the note, e.g. notes add "buy milk"')
            return 2
        text = ask("Note?")
    day = today_str()
    write_note(day, text)
    print(f"Noted in {day}.")
    return 0


def cmd_today(_):
    text = read_day(today_str()).rstrip()
    if not text:
        print(f"No notes yet today. {no_notes_help()}")
        return 0
    print(text)
    return 0


def cmd_day(args):
    day = args[0] if args else None
    if day is None:
        days = list_days()
        if not days:
            print(f"No notes yet. {no_notes_help()}")
            return 0
        if not sys.stdin.isatty():
            complain("notes day needs a date, e.g. notes day 2026-12-09 (see `notes list`)")
            return 2
        options = [(d, f"{n} note{'s' if n != 1 else ''}") for d, n in days]
        day = days[choose("Read which day?", options)][0]
    else:
        resolved = resolve_day(day)
        if resolved is None:
            complain(f"No day called '{day}'. Write a day as 2026-12-10 (see `notes list`).")
            return 1
        day = resolved
    show_day(day)
    return 0


def cmd_search(args):
    word = " ".join(args) if args else None
    if word is None:
        if not sys.stdin.isatty():
            complain("notes search needs a word, e.g. notes search milk")
            return 2
        word = ask("Search for")
    found = 0
    for day in sorted(d for d, _ in list_days()):
        for line in read_day(day).splitlines():
            if word.lower() in line.lower():
                print(f"{day}  {line}")
                found += 1
    if not found:
        print(f"Nothing about '{word}' in your notes.")
    return 0


def cmd_list(_):
    days = list_days()
    if not days:
        print(f"No notes yet. {no_notes_help()}")
        return 0
    width = max(len(day) for day, _ in days)
    for day, number in days:
        plural = "note" if number == 1 else "notes"
        print(f"{day:<{width}}  {number} {plural}")
    return 0


def cmd_edit(args):
    day = resolve_day(args[0]) if args else today_str()
    if day is None:
        complain(f"No day called '{args[0]}'. Write a day as 2026-12-10 (see `notes list`).")
        return 1
    if not sys.stdin.isatty():
        complain("notes edit needs a terminal: it opens the day's file in your editor.")
        return 2
    os.makedirs(NOTES_DIR, exist_ok=True)
    path = day_file(day)
    if not os.path.exists(path):
        open(path, "a", encoding="utf-8").close()
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano")
    if not shutil.which(editor[0]):
        fallback = "vi" if shutil.which("vi") else None
        if fallback:
            editor = [fallback]
        else:
            sys.exit(f"notes: no editor to open it with. Set EDITOR to your editor, or "
                     f"install one (on Ubuntu: sudo apt install nano). The file is {path}.")
    try:
        os.execvp(editor[0], editor + [str(path)])
    except OSError as error:
        sys.exit(f"notes: cannot start the editor {editor[0]} ({error.strerror}). "
                 f"The file is {path}.")


def cmd_help(_):
    print(__doc__.strip())
    return 0


# The menu, in order: command word, label, note.
COMMANDS = [
    ("add", "Write a note", "notes add", cmd_add),
    ("today", "Today's notes", "notes today", cmd_today),
    ("day", "Another day's notes", "notes day", cmd_day),
    ("search", "Find in notes", "notes search", cmd_search),
    ("list", "Days with notes", "notes list", cmd_list),
    ("edit", "Edit today's notes", "notes edit", cmd_edit),
    ("help", "Help", "notes help", cmd_help),
]


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        return cmd_help([])
    commands = {word: run for word, _, _, run in COMMANDS}
    if argv:
        if argv[0] not in commands:
            complain(f"notes: no command called '{argv[0]}' (see `notes help`)")
            return 2
        return commands[argv[0]](argv[1:])
    if not sys.stdin.isatty():
        return cmd_help([])
    picked = choose("notes", [(label, how) for _, label, how, _ in COMMANDS])
    return COMMANDS[picked][3]([])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
