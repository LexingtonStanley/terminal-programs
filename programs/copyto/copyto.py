#!/usr/bin/env python3
# terminal-programs: copyto   (https://github.com/LexingtonStanley/terminal-programs)
"""copyto - copy or move files and folders: on this computer, or to, from or within
a machine you have saved (with scp and ssh).

    copyto               choose what to do, then where from and where to
    copyto <machine>     copy to, from or within that machine
    copyto scp [<machine>]
                         copy to, from or within a machine (scp, or cp over ssh)
    copyto smv [<machine>]
                         move to, from or within a machine: scp, then delete the
                         original once the copy has worked (or mv over ssh)
    copyto cp            copy on this computer
    copyto mv            move on this computer
    copyto add           save a machine
    copyto list          show the saved machines
    copyto forget [<machine>]
                         forget a saved machine (without a name, pick it)
    copyto edit          open the saved machines in your text editor
    copyto share         put the same saved machines on every one of them, and
                         copyto itself where it is missing
    copyto help          show this help

    -n, --dry-run        print the command instead of running it

Where yazi is installed, you pick each path in it instead of typing it, on this
computer and, over ssh, on the machine too:
    l or Right           go into a folder (h or Left goes back out)
    Enter                pick the file or folder under the cursor
    Space                mark several to copy at once, then Enter
    q                    leave yazi and type the path instead
For the place to copy to, picking a file picks the folder it is in.

Before writing over anything already in the folder copied to, copyto asks.

Machines are kept in ~/.config/copyto/machines.json.
"""

import getpass
import json
import os
import posixpath
import re
import secrets
import shlex
import shutil
import select
import socket
import subprocess
import sys
import tempfile
import termios

try:
    import readline
except ImportError:  # builds without readline still work, minus Tab completion
    readline = None

CONFIG_FILE = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "copyto",
    "machines.json",
)
COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
AT_LINE_START = False  # becomes True once copyto has printed something ending in a new line


class Cancelled(Exception):
    """The user backed out of a question."""


def paint(text, *codes):
    """Colour `text` for a terminal; plain when the output is not a terminal."""
    return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m" if COLOUR else text


def complain(text):
    print(paint(text, 31), file=sys.stderr)


# ---------------------------------------------------------------- saved machines


def normalise(entry):
    """Fill in whichever settings one machine left out."""
    return {
        "host": entry["host"],
        "user": entry.get("user") or None,
        "port": int(entry.get("port") or 22),
        "key": entry.get("key") or None,
        "remote_dir": entry.get("remote_dir") or "~",
    }


def load_machines():
    """Read the saved machines, as {name: {host, user, port, key, remote_dir}}."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as file:
            saved = json.load(file)["machines"]
        return {name: normalise(entry) for name, entry in saved.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"copyto: cannot read {CONFIG_FILE} ({error!r}). Fix it with `copyto edit`.")


def machines_text(machines):
    """The saved machines as they are written to machines.json, here and elsewhere."""
    return json.dumps({"machines": machines}, indent=2) + "\n"


def save_machines(machines):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    temporary = CONFIG_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        file.write(machines_text(machines))
    os.replace(temporary, CONFIG_FILE)


# When the same list is on several machines, it holds each of them, this one included.
# This file names the one in the list that is this computer, which its menus leave out.
THIS_FILE = os.path.join(os.path.dirname(CONFIG_FILE), "this")


def this_machine():
    """The name this computer has in the saved machines, if it has one."""
    try:
        with open(THIS_FILE, encoding="utf-8") as file:
            return file.read().strip() or None
    except FileNotFoundError:
        return None


def address(machine):
    """The user@host part of an scp path."""
    return f"{machine['user']}@{machine['host']}" if machine["user"] else machine["host"]


def describe(machine):
    """One machine on one line, for the menus and `copyto list`."""
    text = address(machine)
    if machine["port"] != 22:
        text += f":{machine['port']}"
    text += f"   into {machine['remote_dir']}"
    if machine["key"]:
        text += f"   with {machine['key']}"
    return text


# ---------------------------------------------------------------- asking questions


def read_key(fd):
    """Read one key press: 'up', 'down', 'enter', 'esc', or the character typed."""
    key = os.read(fd, 1)
    if key != b"\x1b":
        return "enter" if key in (b"\r", b"\n") else key.decode(errors="replace")
    # An arrow key sends ESC and two more bytes together; the Esc key sends ESC alone.
    if not select.select([fd], [], [], 0.05)[0]:
        return "esc"
    key += os.read(fd, 2)
    arrows = {"[A": "up", "[B": "down", "OA": "up", "OB": "down"}
    return arrows.get(key[1:].decode(errors="replace"), "other")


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

    Up and down move the highlight, Enter picks the highlighted option, and Esc or
    q backs out. `hotkeys` maps a typed character to an index, to pick in one key.
    """
    if not sys.stdin.isatty():
        raise Cancelled
    global AT_LINE_START
    fd = sys.stdin.fileno()
    out = sys.stdout
    saved = termios.tcgetattr(fd)
    quiet = list(saved)
    quiet[3] &= ~(termios.ECHO | termios.ICANON)  # no echo, and each key arrives at once
    index, first, shown = default, 0, 0
    width = max(len(label) for label, _ in options)
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, quiet)
        if not AT_LINE_START:
            out.write("\n")  # leave the line the shell's prompt is on
        AT_LINE_START = True
        out.write("\x1b[?25l\x1b[?7l")  # with the cursor hidden, and long lines cut rather than wrapped
        while True:
            # Keep the highlighted option on screen when the list is longer than the window.
            visible = min(len(options), max(1, shutil.get_terminal_size().lines - 1))
            first = min(max(first, index - visible + 1), index)

            out.write(f"\x1b[{shown}F\r" if shown else "")  # back to the top of the menu
            out.write("\x1b[K" + fit(paint(heading, 1)) + "\n")
            shown = 1
            for n in range(first, first + visible):
                label, note = options[n]
                if n == index:
                    line = paint(f"  > {label:<{width}}", 1, 36) + "   " + paint(note, 2)
                else:
                    line = f"    {label:<{width}}   " + paint(note, 2)
                out.write("\x1b[K" + fit(line) + "\n")
                shown += 1
            out.flush()

            key = read_key(fd)
            if key == "enter":
                break
            if key in ("esc", "q"):
                raise Cancelled
            if key == "up":
                index = (index - 1) % len(options)
            elif key == "down":
                index = (index + 1) % len(options)
            elif hotkeys and key in hotkeys:
                index = hotkeys[key]
                break
    finally:
        # Rub out the menu, leaving the cursor where it started.
        if shown:
            out.write(f"\x1b[{shown}F\r" + "\x1b[K\n" * shown + f"\x1b[{shown}A\r")
        out.write("\x1b[?7h\x1b[?25h")
        out.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return index


def say(text):
    """Print a line between questions."""
    global AT_LINE_START
    print(text)
    AT_LINE_START = True


def note(heading, *answers):
    """A record of an answer, such as 'Folder: Yes'; several answers go one to a line."""
    say(f"{paint(heading + ':', 2)} " + ("\n" + " " * (len(heading) + 2)).join(answers))


def pick(heading, options, **settings):
    """choose(), followed by a one-line record of the answer, such as 'Folder: Yes'."""
    index = choose(heading, options, **settings)
    note(heading, options[index][0])
    return index


def confirm(heading, default=True):
    """A yes/no question: y, n, or the arrow keys and Enter."""
    return choose(
        heading,
        [("Yes", ""), ("No", "")],
        default=0 if default else 1,
        hotkeys={"y": 0, "n": 1},
    ) == 0


def _complete_path(text, state):
    """Readline completer for paths on this computer; ~ is accepted for your home folder."""
    home = os.path.expanduser("~")
    base = os.path.expanduser(text)
    folder, partial = os.path.split(base)
    try:
        names = os.listdir(folder or ".")
    except OSError:
        return None
    if not partial.startswith("."):  # leave hidden files out unless asked for by name
        names = [name for name in names if not name.startswith(".")]
    matches = sorted(
        os.path.join(folder, name) + ("/" if os.path.isdir(os.path.join(folder, name)) else "")
        for name in names
        if name.startswith(partial)
    )
    if state >= len(matches):
        return None
    match = matches[state]
    return "~" + match[len(home):] if match.startswith(home + os.sep) else match


def _complete_nothing(text, state):
    return None


def ask(question, default=None, paths=False):
    """Ask for one line of input; Enter on its own accepts `default`."""
    if readline:
        readline.set_completer(_complete_path if paths else _complete_nothing)
    hint = paint(f" [{default or 'none'}]", 2) if default is not None else ""
    while True:
        try:
            answer = input(paint(question, 36) + hint + " ").strip()
        except EOFError:
            raise Cancelled from None
        if answer or default is not None:
            return answer or default


def ask_local(question, default=None, check=None):
    """ask() for a path on this computer. `check(path)` returns a complaint, or None."""
    while True:
        path = os.path.abspath(os.path.expanduser(ask(question, default=default, paths=True)))
        problem = check(path) if check else None
        if not problem:
            return path
        complain(problem)


def exists(path):
    return None if os.path.exists(path) else f"Nothing called {path} on this computer."


def is_folder(path):
    if os.path.isdir(path):
        return None
    if os.path.exists(path):
        return f"{path} is a file, not a folder."
    return f"There is no folder called {path} on this computer."


# ---------------------------------------------------------------- picking with yazi
#
# yazi --chooser-file=F writes what Enter picks to F, whole paths one to a line, and
# leaves F empty when q is pressed. Each browse_* returns the picks as a list of
# (path, is_folder), or None when nothing was picked and the path should be typed;
# browse_there also returns the machine's home folder, which copyto will not move.

# Run by sh on the machine: open yazi in folder $2 (~ meaning the home folder), so that
# it writes the picks to $1. The file is made first, readable by this user alone.
REMOTE_BROWSE = (
    'd=$2; case $d in "~") d=$HOME ;; "~/"*) d=$HOME/${d#"~/"} ;; esac; '
    "command -v yazi >/dev/null 2>&1 || exit 127; "
    '(set -C; umask 077; : > "$1") || exit 1; '
    'exec yazi --chooser-file="$1" "$d"'
)
# Then this reads the picks back, one to a line with d (folder) or f in front, and
# deletes the file. yazi puts no new line after the last pick, hence the || test.
# The home folder comes first, with ~ in front.
REMOTE_PICKS = (
    'printf "~ %s\\n" "$HOME"; [ -f "$1" ] || exit 0; '
    'while IFS= read -r p || [ -n "$p" ]; do '
    'if [ -d "$p" ]; then printf "d %s\\n" "$p"; else printf "f %s\\n" "$p"; fi; '
    'done < "$1"; rm -f "$1"'
)


def ssh_command(machine, *options):
    """ssh to `machine`, with its port and key; the command to run there goes on the end."""
    command = ["ssh", *options]
    if machine["port"] != 22:
        command += ["-p", str(machine["port"])]
    if machine["key"]:
        command += ["-i", os.path.abspath(os.path.expanduser(machine["key"]))]
    return command + [address(machine)]


def browse_here(start):
    """Pick in yazi on this computer, starting in the folder `start`."""
    if not sys.stdin.isatty() or not shutil.which("yazi"):
        return None
    with tempfile.TemporaryDirectory(prefix="copyto-") as folder:
        chosen = os.path.join(folder, "chosen")
        subprocess.run(["yazi", f"--chooser-file={chosen}", start])
        try:
            with open(chosen, encoding="utf-8", errors="surrogateescape") as file:
                paths = [path for path in file.read().split("\n") if path]
        except FileNotFoundError:
            paths = []
    return [(path, os.path.isdir(path)) for path in paths] or None


def browse_there(name, machine, start):
    """Pick in yazi on the machine, over ssh, starting in the folder `start` there.
    Returns the picks and the machine's home folder, each None when not found out."""
    if not sys.stdin.isatty():
        return None, None
    chosen = f"/tmp/copyto-{secrets.token_hex(8)}"  # on the machine
    quiet = ("-o", "LogLevel=ERROR")  # no "Connection to ... closed." when yazi ends
    shown = subprocess.run(
        ssh_command(machine, *quiet, "-t")
        + [shlex.join(["sh", "-c", REMOTE_BROWSE, "sh", chosen, start])]
    )
    if shown.returncode == 127:
        complain(f"yazi is not installed on {name}, so type the path instead.")
        return None, None
    if shown.returncode == 255:  # ssh itself failed, and has said why
        return None, None
    picks = subprocess.run(
        ssh_command(machine, *quiet) + [shlex.join(["sh", "-c", REMOTE_PICKS, "sh", chosen])],
        stdout=subprocess.PIPE,
        text=True,
        errors="surrogateescape",
    ).stdout.splitlines()
    home = next((line[2:] for line in picks if line.startswith("~ ")), None) or None
    picked = [(line[2:], line[0] == "d") for line in picks if line[:2] in ("d ", "f ")]
    return picked or None, home


def folder_of(picked, where):
    """The one folder to copy to, out of yazi's picks: a file stands for its folder."""
    if len(picked) > 1:
        complain("Pick one folder to copy to, not several.")
        return None
    path, is_dir = picked[0]
    path = path if is_dir else where.dirname(path)
    note("To", path)
    return path


# ---------------------------------------------------------------- what is there already
#
# Before anything is written over, copyto looks in the folder copied to for the names
# being copied, and asks what to do about any that are there already.

# Run by sh on the machine: exit 3 if the folder $1 is a file; otherwise print which of
# the names after it are in it, each followed by a NUL.
REMOTE_TAKEN = (
    'd=$1; shift; if [ -e "$d" ] && [ ! -d "$d" ]; then exit 3; fi; '
    'for n do if [ -e "$d/$n" ] || [ -L "$d/$n" ]; then printf "%s\\0" "$n"; fi; done'
)


def name_in_folder(path):
    """The name `path` has once it is copied into a folder."""
    return posixpath.basename(posixpath.normpath(path))


def names_of(picked):
    """The names `picked` would have in the folder copied to, where they can be known."""
    names = (name_in_folder(path) for path, _ in picked)
    return [name for name in names if name not in ("", ".", "..")]


def taken_here(folder, picked):
    """Which of the names of `picked` are in `folder` on this computer already."""
    return [name for name in names_of(picked) if os.path.lexists(os.path.join(folder, name))]


def taken_there(name, machine, folder, picked):
    """Which of the names of `picked` are in `folder` on the machine already; None when
    `folder` is a file there."""
    names = names_of(picked)
    found = subprocess.run(
        ssh_command(machine, "-o", "LogLevel=ERROR")
        + [shlex.join(["sh", "-c", REMOTE_TAKEN, "sh", relative_to_home(folder), *names])],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        errors="surrogateescape",
    )
    if found.returncode == 3:
        return None
    if found.returncode:
        complain(f"Could not look in {folder} on {name}, so nothing there was checked.")
        return []
    return [entry for entry in found.stdout.split("\0") if entry]


def ask_to_replace(picked, taken, move):
    """Ask before writing over what is in the folder copied to already, which `taken`
    names. Returns what to go ahead with: `picked`, less any to leave alone."""
    if not taken:
        return picked
    verb = "move" if move else "copy"
    note("Already there", *taken)
    rest = [entry for entry in picked if name_in_folder(entry[0]) not in taken]
    options = [("Yes", "replace them: files with the same names are written over")]
    if rest:
        others = "the other one" if len(rest) == 1 else f"the other {len(rest)}"
        options.append(("No", f"leave them as they are, and {verb} {others}"))
    options.append(("Cancel", f"{verb} nothing"))
    answer = options[pick("Overwrite", options, default=1)][0]
    if answer == "Cancel":
        raise Cancelled
    return picked if answer == "Yes" else rest


# ---------------------------------------------------------------- copying and moving
#
# Whatever is copied keeps its name, so the place to copy to is always a folder.
# Copying the same thing there again replaces the old copy, instead of nesting it,
# once you have said yes to that.
# Each path is picked in yazi where it can be, and typed where it cannot.

# What copyto can do: the word that asks for it, and its place in the first menu.
OPERATIONS = {
    "scp": ("Copy to, from or within a machine", "scp, or cp over ssh"),
    "smv": ("Move to, from or within a machine", "scp then delete the original, or mv over ssh"),
    "cp": ("Copy on this computer", "cp"),
    "mv": ("Move on this computer", "mv"),
}


def sources_here():
    """What to copy from this computer, as [(path, is_folder)], and whether it was typed."""
    picked = browse_here(os.getcwd())
    if picked:
        note("From", *(path for path, _ in picked))
        return picked, False
    source = ask_local("From (on this computer, Tab completes)", check=exists)
    return [(source, os.path.isdir(source))], True


def folder_here():
    """The folder on this computer to copy to: picked in yazi, or typed."""
    picked = browse_here(os.getcwd())
    return (picked and folder_of(picked, os.path)) or ask_local(
        "To (a folder on this computer, Tab completes)", default=".", check=is_folder
    )


def check_movable_here(paths):
    """Stop before moving the home folder, or a folder with it inside such as /, away."""
    home = os.path.realpath(os.path.expanduser("~"))
    for path in paths:
        if os.path.commonpath([os.path.realpath(path), home]) == os.path.realpath(path):
            sys.exit(f"copyto: will not move {path}, which holds your home folder; copy it instead.")


def sources_there(name, machine):
    """What to copy from the machine, as [(path, is_folder)], and its home folder if known.
    A typed path has None for is_folder: only the machine could say."""
    picked, home = browse_there(name, machine, machine["remote_dir"])
    if picked:
        note("From", *(path for path, _ in picked))
        return picked, home
    return [(ask(f"From (on {name})"), None)], home


def folder_there(name, machine, picked):
    """The folder on the machine to copy `picked` to, picked in yazi or typed, and which
    of the names of `picked` are in it already."""
    chosen, _ = browse_there(name, machine, machine["remote_dir"])
    folder = chosen and folder_of(chosen, posixpath)
    while True:
        folder = folder or ask(f"To (a folder on {name})", default=machine["remote_dir"])
        taken = taken_there(name, machine, folder, picked)
        if taken is not None:
            return folder, taken
        complain(f"{folder} is a file on {name}, not a folder.")
        folder = None


def relative_to_home(path):
    """A path on the machine with ~ taken off: ssh, like scp, starts in the home folder."""
    return (path[2:] or ".") if path == "~" or path.startswith("~/") else path


def check_movable_there(paths, home):
    """Stop before moving the machine's home folder, or a folder with it inside such as /.
    Without `home`, only the plain ways of writing those can be caught."""
    for path in map(relative_to_home, paths):
        if home:
            path = posixpath.normpath(posixpath.join(home, path))
            holds_home = posixpath.commonpath([path, home]) == path
        else:
            holds_home = posixpath.normpath(path) in (".", "/")
        if holds_home:
            sys.exit("copyto: will not move the machine's home folder, or a folder holding it;"
                     " copy it instead.")


def on_the_machine(machine, *words):
    """ssh running `words` on the machine. Paths in them must be quoted() first."""
    return ssh_command(machine) + [" ".join(words)]


def quoted(paths):
    """Paths on the machine, ready for its shell."""
    return [shlex.quote(relative_to_home(path)) for path in paths]


def transfer_here(move, dry_run):
    """Copy (cp) or move (mv) on this computer."""
    picked, _ = sources_here()
    if move:
        check_movable_here([path for path, _ in picked])
    target = folder_here()
    picked = ask_to_replace(picked, taken_here(target, picked), move)
    sources = [path for path, _ in picked]
    if move:
        command = ["mv", *sources, target]
    else:
        command = ["cp"] + (["-r"] if any(is_dir for _, is_dir in picked) else []) + sources
        command += [target]
    return carry_out([command], dry_run)


def plan_within(name, machine, move):
    """cp or mv from one place on the machine to another, run there over ssh."""
    picked, home = sources_there(name, machine)
    if move:
        check_movable_there([path for path, _ in picked], home)
    target, taken = folder_there(name, machine, picked)
    picked = ask_to_replace(picked, taken, move)
    sources = [path for path, _ in picked]
    if move:
        return on_the_machine(machine, "mv", "--", *quoted(sources + [target]))
    # cp -r is harmless for a file, so a typed path, which only the machine could check, has it.
    recursive = ["-r"] if any(is_dir is not False for _, is_dir in picked) else []
    return on_the_machine(machine, "cp", *recursive, "--", *quoted(sources + [target]))


def plan_transfer(name, machine, move):
    """Ask where from and where to, and return the commands to run, in turn: the scp,
    and for a move the deleting of the original after it; or the cp or mv on the machine.
    Also returns, for a move that deletes, where the original is deleted."""
    direction = pick(
        "Direction",
        [
            (f"Send to {name}", "from this computer"),
            (f"Fetch from {name}", "to this computer"),
            (f"Within {name}", f"from one folder on {name} to another"),
        ],
    )
    if direction == 2:
        return [plan_within(name, machine, move)], None
    sending = direction == 0

    hint = None
    if sending:
        picked, typed = sources_here()
        if typed:
            source, is_dir = picked[0]
            hint = f"{source} is {'a folder' if is_dir else 'a file'} on this computer"
        if move:
            check_movable_here([path for path, _ in picked])
        target, taken = folder_there(name, machine, picked)
    else:
        picked, home = sources_there(name, machine)
        source, is_dir = picked[0]
        if is_dir is None:  # typed: only a login to the machine could tell, so ask
            hint = f"only {name} can say whether {source} is a folder or a file"
        if move:
            check_movable_there([path for path, _ in picked], home)
        target = folder_here()
        taken = taken_here(target, picked)

    if hint is None:
        # Whatever was picked in yazi is known to be a folder or a file: no need to ask.
        folder = any(is_dir for _, is_dir in picked)
        note("Folder", "Yes" if folder else "No")
    else:
        print(paint(f"({hint})", 2))
        # scp -r is harmless for a single file, so when in doubt copying the folder is
        # the safer guess.
        folder = picked[0][1]
        folder = pick(
            "Folder",
            [("Yes", "copy the whole folder, with everything in it (-r)"), ("No", "copy one file")],
            default=0 if folder is None or folder else 1,
        ) == 0
    picked = ask_to_replace(picked, taken, move)

    command = ["scp"] + (["-r"] if folder else [])
    if machine["port"] != 22:
        command += ["-P", str(machine["port"])]
    if machine["key"]:
        command += ["-i", os.path.abspath(os.path.expanduser(machine["key"]))]
    remote = address(machine)
    sources = [path for path, _ in picked]
    if sending:
        command += sources + [f"{remote}:{target}"]
    else:
        command += [f"{remote}:{source}" for source in sources] + [target]
    if not move:
        return [command], None

    # A move is the copy, then deleting the original, and only once the copy has worked.
    recursive = ["-r"] if folder else []
    if sending:
        delete = ["rm", *recursive, *sources]
    else:
        delete = on_the_machine(machine, "rm", *recursive, "--", *quoted(sources))
    return [command, delete], "on this computer" if sending else f"on {name}"


def transfer_there(name, machine, move, dry_run):
    """Copy or move to, from or within a machine."""
    note("Machine", name)
    commands, deleted_where = plan_transfer(name, machine, move)
    return carry_out(commands, dry_run, deleted_where)


def typed(command):
    """`command` as you would type it. What ssh runs on the machine has quotes of its
    own, which read better inside double quotes, when nothing else in it is special there."""
    last = command[-1]
    if command[0] == "ssh" and "'" in last and not any(c in last for c in '"$`\\!'):
        return f'{shlex.join(command[:-1])} "{last}"'
    return shlex.join(command)


def carry_out(commands, dry_run, deleted_where=None):
    """Show `commands` the way they would be typed, and run them in turn if asked to.
    Each runs only when the one before it worked. When the last of them deletes the
    original (`deleted_where` says where), the question says so, and offers No."""
    print(paint(" && ".join(map(typed, commands)), 32))
    if dry_run:
        return 0
    question = "Run it?"
    if deleted_where:
        question = f"Run it? This is a move: once copied, the original {deleted_where} is deleted."
    if not confirm(question, default=not deleted_where):
        print(paint("Not run.", 2))
        return 0
    for step, command in enumerate(commands):
        try:
            status = subprocess.run(command).returncode
        except FileNotFoundError:
            hint = " (on Ubuntu: sudo apt install openssh-client)" if command[0] in ("scp", "ssh") else ""
            sys.exit(f"copyto: {command[0]} is not installed{hint}")
        if status:
            if step < len(commands) - 1:  # only a move has a second step: the deleting
                complain("The copy did not finish, so the original was left where it was.")
            return status
    return 0


# ---------------------------------------------------------------- sharing the list
#
# `copyto share` puts one list of machines on all of them, this computer's entry
# included, so that each can copy with all the others. Each machine's own entry is
# left out of its menus by the file next to its list that names it.

# Run by python3 on a machine: what copyto has there, as JSON.
REMOTE_LOOK = """
import json, os, shutil
folder = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "copyto")
def read(name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return None
installed = shutil.which("copyto") or os.access(os.path.expanduser("~/.local/bin/copyto"), os.X_OK)
print(json.dumps({"installed": bool(installed), "this": (read("this") or "").strip(),
                  "machines": read("machines.json")}))
"""
# Run by sh on a machine: save the list arriving on stdin, and $1 as that machine's name in it.
REMOTE_SAVE = (
    'c=${XDG_CONFIG_HOME:-$HOME/.config}/copyto; mkdir -p "$c" && '
    'cat > "$c/machines.json.tmp" && mv -f "$c/machines.json.tmp" "$c/machines.json" && '
    'printf "%s\\n" "$1" > "$c/this"'
)
# Run by sh on a machine: install the copyto arriving on stdin in ~/.local/bin.
REMOTE_INSTALL = (
    'b=$HOME/.local/bin; mkdir -p "$b" && cat > "$b/copyto.tmp" && '
    'chmod 755 "$b/copyto.tmp" && mv -f "$b/copyto.tmp" "$b/copyto"'
)


def run_there(machine, words, **settings):
    """Run `words` on the machine over ssh, giving up on it after 10 seconds unanswered."""
    quiet = ("-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10")
    return subprocess.run(
        ssh_command(machine, *quiet) + [shlex.join(words)], text=True, **settings
    )


def ask_about_this_machine(machines):
    """The first time the list is shared: how the other machines reach this one."""
    say(paint("How do your other machines reach this computer? (asked only once)", 2))
    host = socket.gethostname()
    name = ask_name("Name for this computer", (), default=host.split(".")[0])
    if name in machines:
        say(paint(f"(the {name} already saved is taken to be this computer)", 2))
    else:
        machines[name] = normalise({
            "host": ask("Host name or IP address", default=host),
            "user": ask("Username", default=getpass.getuser()),
            "port": ask_port(),
            "remote_dir": ask("Folder to copy into by default (on this computer)", default="~"),
        })
        save_machines(machines)
    with open(THIS_FILE, "w", encoding="utf-8") as file:
        file.write(name + "\n")
    return name


def look_at(name, machine):
    """What copyto has on the machine, or None when it cannot be found out."""
    found = run_there(machine, ["python3", "-c", REMOTE_LOOK],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    if found.returncode == 255:
        complain(f"{name}: could not connect, so it is left out this time.")
        return None
    if found.returncode == 127:
        complain(f"{name}: has no python3, which copyto needs, so it is left out.")
        return None
    try:
        if found.returncode:
            raise ValueError
        found = json.loads(found.stdout)
        saved = json.loads(found["machines"])["machines"] if found["machines"] else {}
        found["machines"] = {other: normalise(entry) for other, entry in saved.items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        complain(f"{name}: what copyto has saved there cannot be read, so it is left alone."
                 " Fix it there with `copyto edit`.")
        return None
    return found


def cmd_share(_, forgotten=None):
    """Put the same list of machines on all of them, adding to it any that one of them
    has saved and this list has not, and install copyto where it is missing. A machine
    `forgotten` here is taken off every list."""
    this = this_machine() or ask_about_this_machine(load_machines())
    machines = load_machines()
    if not any(name != this for name in machines):
        say("No other machines saved yet. Add one with `copyto add`.")
        return 0

    found, waiting = {}, sorted(name for name in machines if name != this)
    while waiting:
        name = waiting.pop(0)
        look = look_at(name, machines[name])
        if look is None:
            continue
        found[name] = look
        for other, entry in sorted(look["machines"].items()):
            # Its own entry, one forgotten, and one known here under another name stay out.
            same = (entry["host"], entry["user"])
            if other in machines or other in (look["this"], forgotten) \
                    or any((e["host"], e["user"]) == same for e in machines.values()):
                continue
            machines[other] = entry
            waiting.append(other)
            say(f"{name}: has {other} saved, so it is added to the list")
    save_machines(machines)
    if not found:
        return 1

    missing = [name for name in found if not found[name]["installed"]]
    install = (
        bool(missing) and forgotten is None
        and confirm(f"Install copyto on {', '.join(missing)} too, in ~/.local/bin?")
    )
    with open(os.path.realpath(__file__), encoding="utf-8") as file:
        program = file.read()
    text, failed = machines_text(machines), 0
    for name in found:
        added = ""
        if install and name in missing:
            if run_there(machines[name], ["sh", "-c", REMOTE_INSTALL], input=program).returncode:
                complain(f"{name}: could not install copyto there.")
            else:
                added = ", and copyto"
        if run_there(machines[name], ["sh", "-c", REMOTE_SAVE, "sh", name], input=text).returncode:
            complain(f"{name}: could not save the list there.")
            failed += 1
        else:
            say(paint(f"{name}: has the list{added}", 32))
    say(f"The list: {', '.join(sorted(machines))}")
    return 1 if failed else 0


# ---------------------------------------------------------------- commands


def ask_name(question, taken, default=None):
    """A name for a machine: one word, and neither a copyto command nor in `taken`."""
    while True:
        name = ask(question, default=default)
        if name not in COMMANDS and name not in OPERATIONS and name not in taken \
                and not any(c.isspace() for c in name):
            return name
        complain("That name is taken; pick one word that is not a copyto command.")


def ask_port():
    while True:
        try:
            return int(ask("SSH port", default="22"))
        except ValueError:
            complain("The port is a number, such as 22.")


def add_machine(offer_to_share):
    """Ask about a machine, save it, and return its name."""
    machines = load_machines()
    name = ask_name("Short name for the machine (e.g. pi, nas, work)", machines)
    machine = {
        "host": ask("Host name or IP address"),
        "user": ask("Username", default=getpass.getuser()),
        "port": ask_port(),
        "key": ask("SSH key file", default="", paths=True) or None,
        "remote_dir": ask("Folder to copy into by default (on the machine)", default="~"),
    }
    machines[name] = machine
    save_machines(machines)
    print(f"Saved {name}.")

    connected = None
    if confirm(f"Test the connection to {name} now?", default=True):
        print(paint("(ssh may ask for your password, and whether to trust the machine)", 2))
        test = ["ssh", "-p", str(machine["port"]), "-o", "ConnectTimeout=10"]
        if machine["key"]:
            test += ["-i", os.path.expanduser(machine["key"])]
        connected = subprocess.run(test + [address(machine), "true"]).returncode == 0
        if connected:
            print(paint(f"Connected to {name}.", 32))
        else:
            complain(f"Could not connect to {name}. Change the details with `copyto edit`.")
    if not offer_to_share:
        print(paint("(`copyto share` puts it on your other machines too)", 2))
    elif connected is not False and confirm("Share the list with your other machines too?"):
        cmd_share([])
    return name


def cmd_add(_):
    add_machine(offer_to_share=True)


def cmd_list(_):
    machines = load_machines()
    if not machines:
        print("No machines saved yet. Add one with `copyto add`.")
        return
    names, this = sorted(machines), this_machine()
    for name in names:
        here = "   (this computer)" if name == this else ""
        print(f"{name:<{max(map(len, names))}}  {describe(machines[name])}{here}")


def cmd_forget(args):
    machines = load_machines()
    if not args and machines and sys.stdin.isatty():
        names = sorted(machines)
        args = [names[choose("Forget which machine?", [(n, describe(machines[n])) for n in names])]]
    if not args:
        sys.exit("usage: copyto forget <machine>   (see `copyto list`)")
    if args[0] not in machines:
        sys.exit(f"copyto: no machine called '{args[0]}' (see `copyto list`)")
    del machines[args[0]]
    save_machines(machines)
    print(f"Removed {args[0]}.")
    this = this_machine()
    if args[0] == this:  # this computer: the next share asks about it again
        os.remove(THIS_FILE)
    elif this and sys.stdin.isatty() and any(name != this for name in machines) \
            and confirm(f"Forget {args[0]} on your other machines too?"):
        return cmd_share([], forgotten=args[0])


def cmd_edit(_):
    if not os.path.exists(CONFIG_FILE):
        save_machines({})
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano")
    try:
        os.execvp(editor[0], editor + [CONFIG_FILE])
    except OSError as error:
        sys.exit(f"copyto: cannot start the editor {editor[0]} ({error.strerror}). "
                 f"The file is {CONFIG_FILE}.")


def cmd_help(_):
    print(__doc__.strip())


COMMANDS = {
    "add": cmd_add,
    "list": cmd_list,
    "forget": cmd_forget,
    "edit": cmd_edit,
    "share": cmd_share,
    "help": cmd_help,
}


def main(argv):
    dry_run, words = False, []
    for arg in argv:
        if arg in ("-n", "--dry-run"):
            dry_run = True
        elif arg in ("-h", "--help"):
            cmd_help([])
            return 0
        else:
            words.append(arg)

    if words and words[0] in COMMANDS:
        return COMMANDS[words[0]](words[1:])
    operation = words.pop(0) if words and words[0] in OPERATIONS else None
    if len(words) > (0 if operation in ("cp", "mv") else 1):
        sys.exit("usage: copyto [<machine> | scp [<machine>] | smv [<machine>] | cp | mv]"
                 " [-n | --dry-run]")
    if operation is None:
        # A machine named on its own means a copy with it; otherwise, ask what to do.
        operation = "scp" if words else list(OPERATIONS)[pick("What", list(OPERATIONS.values()))]
    if operation in ("cp", "mv"):
        return transfer_here(operation == "mv", dry_run)

    machines, this = load_machines(), this_machine()
    name = words[0] if words else None
    if name is not None and name not in machines:
        sys.exit(f"copyto: no machine called '{name}' (see `copyto list`)")
    if name is not None and name == this:
        sys.exit(f"copyto: {name} is this computer; use `copyto cp` or `copyto mv` here.")
    names = sorted(n for n in machines if n != this)
    if name is None and not names:
        say("No machines saved yet.")
        if not confirm("Add one now?", default=True):
            return 0
        name = add_machine(offer_to_share=False)
    elif name is None:
        options = [(n, describe(machines[n])) for n in names]
        index = choose("Machine", options + [("Add a machine", "save another one to copy with")])
        name = names[index] if index < len(names) else add_machine(offer_to_share=False)
    return transfer_there(name, load_machines()[name], operation == "smv", dry_run)


if __name__ == "__main__":
    if readline:
        readline.parse_and_bind("tab: complete")
        readline.set_completer_delims(" \t\n")  # a path is one word, slashes and ~ included
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        print(paint("Cancelled.", 2))
        sys.exit(130)
