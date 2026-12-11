#!/usr/bin/env python3
# terminal-programs: room   (https://github.com/LexingtonStanley/terminal-programs)
"""room - find what is filling your disks and remove what you no longer need.

    room                 open the menu
    room disks           show free space on each disk
    room scan [folder]   show the largest things in a folder; on a terminal,
                         Enter opens a folder or shows a file's full path
    room clean [folder]  pick something to delete, after seeing the real command
    room help            show this help

With no folder, scan and clean offer your home folder. They need a folder when
input is not a terminal. clean always needs a terminal: it asks before deleting,
with No as the answer offered, and never deletes your home folder or a folder
holding it.

room uses df, du and rm from coreutils. It keeps no settings.
"""

import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
MOUNTS = os.environ.get("ROOM_MOUNTS", "/proc/self/mounts")  # the tests point it elsewhere


class Cancelled(Exception):
    """The user backed out of a question."""


class RoomError(Exception):
    """Something went wrong; its message says what to do next."""

    def __init__(self, message, status=1):
        super().__init__(message)
        self.status = status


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
    """Offer (label, note) pairs. Arrows move, Enter picks, Esc or q backs out."""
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
        if shown:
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
    """A record of an answer, such as 'Folder: /home/me'."""
    print(f"{paint(heading + ':', 2)} " + ("\n" + " " * (len(heading) + 2)).join(answers))


# ---------------------------------------------------------------- reading the machine


def require(program):
    """Check a coreutils program before trying to use it."""
    if not shutil.which(program):
        raise RoomError(
            f"room: {program} is not installed. On Ubuntu or Debian, install it with "
            "`sudo apt install coreutils`, then try again."
        )


def capture(command):
    """Read a system command's output, with a useful error if it cannot start."""
    require(command[0])
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="surrogateescape",
        )
    except OSError as error:
        raise RoomError(
            f"room: could not run {command[0]} ({error.strerror}). "
            "Check that it can be run, then try again."
        )


def human_size(size):
    """A byte count in the form people expect from df and du."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024 or unit == "PB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def is_folder(path):
    """A folder room can look inside; a link to one is only the link itself."""
    return os.path.isdir(path) and not os.path.islink(path)


def measure(folder):
    """Return (total bytes, immediate children), largest child first.

    du -a includes files as well as folders, and -0 keeps names containing whitespace
    or newlines in one record. -x stays on one disk rather than counting disks mounted
    inside this folder.
    """
    waiting = sys.stderr.isatty()  # a big folder takes du a while: say so meanwhile
    if waiting:
        sys.stderr.write(paint(f"Measuring {folder} (a big folder takes a minute or two)", 2))
        sys.stderr.flush()
    try:
        done = capture(["du", "-x", "-B1", "-a", "-d1", "-0", "--", folder])
    finally:
        if waiting:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()
    root = os.path.normpath(folder)
    total, children = 0, []
    for record in done.stdout.split("\0"):
        if not record:
            continue
        number, tab, path = record.partition("\t")
        if not tab or not number.isdigit():
            raise RoomError(
                f"room: could not understand du's answer for {folder}. "
                "Update coreutils, then try again."
            )
        size = int(number)
        if os.path.normpath(path) == root:
            total = size
        else:
            children.append((path, size, is_folder(path)))
    if done.returncode and not children:
        detail = done.stderr.strip().splitlines()
        detail = f" du said: {detail[0]}" if detail else ""
        raise RoomError(
            f"room: could not measure {folder}.{detail} "
            "Check the folder and its permissions, or try a folder you own."
        )
    if done.returncode:
        complain(
            "Some folders could not be read, so their sizes may be too small. "
            "Check their permissions, or scan a folder you own."
        )
    children.sort(key=lambda child: (-child[1], child[0]))
    return total, children


def show_free(folder):
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    print(f"Free on this disk: {human_size(free)}")


def folder_argument(args, action):
    """The folder named on the command line, or ask with home as the likely answer."""
    if len(args) > 1:
        raise RoomError(f"usage: room {action} [folder]   (see `room help`)", 2)
    if not args and not sys.stdin.isatty():
        raise RoomError(
            f"room {action} needs a folder when input is not a terminal. "
            f"Try `room {action} ~`.",
            2,
        )
    while True:
        given = args[0] if args else ask("Which folder?", default="~")
        folder = os.path.abspath(os.path.expanduser(given))
        if os.path.isdir(folder):
            return folder
        if os.path.exists(folder):
            problem = f"{folder} is not a folder."
        else:
            problem = f"There is no folder called {folder}."
        if args or not sys.stdin.isatty():
            raise RoomError(f"room: {problem} Choose an existing folder, such as ~.")
        complain(problem + " Try again.")


# ---------------------------------------------------------------- what it does


def read_only_mounts():
    """Where something read-only is mounted: an AppImage, a snap, a CD. There is no room
    to make on those, so room disks leaves them out."""
    found = set()
    try:
        with open(MOUNTS, encoding="utf-8", errors="surrogateescape") as file:
            for line in file:
                fields = line.split()
                if len(fields) >= 4 and "ro" in fields[3].split(","):
                    # spaces and the like are written as octal escapes, \040
                    found.add(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[1]))
    except OSError:
        pass
    return found


def cmd_disks(args):
    if args:
        raise RoomError("usage: room disks   (see `room help`)", 2)
    command = ["df", "-h", "-P", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "efivarfs"]
    done = capture(command)
    if done.returncode:
        detail = done.stderr.strip()
        raise RoomError(
            f"room: could not read disk space.{(' ' + detail) if detail else ''} "
            "Check the disks with `df -h`, then try again."
        )
    lines = done.stdout.splitlines()
    fixed = read_only_mounts()
    print("\n".join(lines[:1] + [line for line in lines[1:]
                                 if not any(line.endswith(" " + mount) for mount in fixed)]))
    return 0


def browse(folder, cleaning):
    """Explore the largest things first; in cleaning mode, offer deletion too."""
    current, parents = folder, []
    while True:
        measured = measure(current)
        total, children = measured
        options = [
            (os.path.basename(path) + ("/" if folder_child else ""), human_size(size))
            for path, size, folder_child in children
        ]
        if parents:
            options.append(("Up one folder", parents[-1]))
        options.append(("Done", "leave room"))
        picked = choose(f"{current} — {human_size(total)}", options)
        if picked == len(options) - 1:
            return 0
        if parents and picked == len(options) - 2:
            current = parents.pop()
            continue

        path, size, folder_child = children[picked]
        if not cleaning:
            if folder_child:
                parents.append(current)
                current = path
            else:
                note("File", path)
                note("Size", human_size(size))
                print(f"To make room, run `room clean {shlex.quote(current)}` and pick it.")
                return 0
            continue

        if folder_child:
            action = choose(
                f"{path} — {human_size(size)}",
                [
                    ("Look inside", "find something smaller to remove"),
                    ("Delete whole folder", "including everything in it"),
                    ("Back", "choose something else"),
                ],
            )
            if action == 2:
                continue
            if action == 0:
                parents.append(current)
                current = path
                continue
        return delete(path, size)


def delete(path, size):
    """Show and confirm one rm command, with the safe answer offered."""
    target, home = os.path.realpath(path), os.path.realpath(os.path.expanduser("~"))
    if target == os.path.sep or os.path.commonpath([target, home]) == target:
        raise RoomError(
            f"room: will not delete {path}, your home folder, or a folder holding it. "
            "Pick something inside instead."
        )
    if not os.path.lexists(path):
        print(f"{path} is already gone. Nothing was deleted.")
        return 0

    # --one-file-system: a disk mounted somewhere inside is left alone, as du -x left
    # it out of the size shown.
    command = ["rm"] + (["-r", "--one-file-system"] if is_folder(path) else []) + ["--", path]
    require("rm")
    print(paint(shlex.join(command), 32))
    if not confirm(f"Delete {path} ({human_size(size)})? This cannot be undone.", default=False):
        print(paint("Not deleted.", 2))
        return 0
    try:
        done = subprocess.run(command)
    except OSError as error:
        raise RoomError(
            f"room: could not run rm ({error.strerror}). Check coreutils, then try again."
        )
    if done.returncode:
        raise RoomError(
            f"room: could not delete {path}. Read the error above, check its permissions, "
            "and try again.",
            done.returncode,
        )
    print(paint(f"Deleted {path}.", 32))
    show_free(os.path.dirname(path) or ".")
    return 0


def cmd_scan(args):
    folder = folder_argument(args, "scan")
    note("Folder", folder)
    if sys.stdin.isatty():
        return browse(folder, cleaning=False)
    total, children = measure(folder)
    print(f"{human_size(total)} in {folder}")
    for path, size, folder_child in children:
        print(f"{human_size(size):>9}  {path}{'/' if folder_child else ''}")
    show_free(folder)
    return 0


def cmd_clean(args):
    if len(args) > 1:
        raise RoomError("usage: room clean [folder]   (see `room help`)", 2)
    if not sys.stdin.isatty():
        raise RoomError(
            "room clean needs a terminal so it can ask before deleting. "
            "Use `room scan FOLDER` to look first, then `rm` yourself if you are sure.",
            2,
        )
    folder = folder_argument(args, "clean")
    note("Folder", folder)
    return browse(folder, cleaning=True)


def cmd_help(_):
    print(__doc__.strip())
    return 0


# The menu, in order: command word, label, note.
COMMANDS = [
    ("disks", "See free disk space", "room disks", cmd_disks),
    ("scan", "Find what is using space", "room scan", cmd_scan),
    ("clean", "Delete something to make room", "room clean", cmd_clean),
    ("help", "Help", "room help", cmd_help),
]


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        return cmd_help([])
    commands = {word: run for word, _, _, run in COMMANDS}
    if argv:
        if argv[0] not in commands:
            raise RoomError(f"room: no command called '{argv[0]}' (see `room help`)", 2)
        return commands[argv[0]](argv[1:])
    if not sys.stdin.isatty():
        return cmd_help([])
    picked = choose("room", [(label, how) for _, label, how, _ in COMMANDS])
    return COMMANDS[picked][3]([])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
    except RoomError as error:
        complain(str(error))
        sys.exit(error.status)
