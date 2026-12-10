#!/usr/bin/env python3
"""copyto - copy a file or folder to or from a machine you have saved, using scp.

    copyto               pick a machine, then say where from, where to, folder or not
    copyto <machine>     same, starting with that machine already chosen
    copyto add           save a machine
    copyto list          show the saved machines
    copyto rm <machine>  forget a machine
    copyto edit          open the saved machines in your text editor
    copyto help          show this help

    -n, --dry-run        print the scp command instead of running it

Where yazi is installed, you pick each path in it instead of typing it, on this
computer and, over ssh, on the machine too:
    l or Right           go into a folder (h or Left goes back out)
    Enter                pick the file or folder under the cursor
    Space                mark several to copy at once, then Enter
    q                    leave yazi and type the path instead
For the place to copy to, picking a file picks the folder it is in.

Machines are kept in ~/.config/copyto/machines.json.
"""

import getpass
import json
import os
import posixpath
import secrets
import shlex
import shutil
import select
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


def save_machines(machines):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    temporary = CONFIG_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump({"machines": machines}, file, indent=2)
        file.write("\n")
    os.replace(temporary, CONFIG_FILE)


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
        out.write("\x1b[?25l")  # with the cursor hidden
        while True:
            # Keep the highlighted option on screen when the list is longer than the window.
            visible = min(len(options), max(1, shutil.get_terminal_size().lines - 1))
            first = min(max(first, index - visible + 1), index)

            out.write(f"\x1b[{shown}F\r" if shown else "")  # back to the top of the menu
            out.write("\x1b[K" + paint(heading, 1) + "\n")
            shown = 1
            for n in range(first, first + visible):
                label, note = options[n]
                if n == index:
                    line = paint(f"  > {label:<{width}}", 1, 36) + "   " + paint(note, 2)
                else:
                    line = f"    {label:<{width}}   " + paint(note, 2)
                out.write("\x1b[K" + line + "\n")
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
        out.write("\x1b[?25h")
        out.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return index


def note(heading, *answers):
    """A record of an answer, such as 'Folder: Yes'; several answers go one to a line."""
    print(f"{paint(heading + ':', 2)} " + ("\n" + " " * (len(heading) + 2)).join(answers))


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
# (path, is_folder), or None when nothing was picked and the path should be typed.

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
REMOTE_PICKS = (
    '[ -f "$1" ] || exit 0; '
    'while IFS= read -r p || [ -n "$p" ]; do '
    'if [ -d "$p" ]; then printf "d %s\\n" "$p"; else printf "f %s\\n" "$p"; fi; '
    'done < "$1"; rm -f "$1"'
)


def ssh_command(machine, *options):
    """ssh to `machine`, with its port and key; the command to run there goes on the end."""
    command = ["ssh", "-o", "LogLevel=ERROR", *options, "-p", str(machine["port"])]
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
    """Pick in yazi on the machine, over ssh, starting in the folder `start` there."""
    if not sys.stdin.isatty():
        return None
    chosen = f"/tmp/copyto-{secrets.token_hex(8)}"  # on the machine
    shown = subprocess.run(
        ssh_command(machine, "-t") + [shlex.join(["sh", "-c", REMOTE_BROWSE, "sh", chosen, start])]
    )
    if shown.returncode == 127:
        complain(f"yazi is not installed on {name}, so type the path instead.")
        return None
    if shown.returncode == 255:  # ssh itself failed, and has said why
        return None
    picks = subprocess.run(
        ssh_command(machine) + [shlex.join(["sh", "-c", REMOTE_PICKS, "sh", chosen])],
        stdout=subprocess.PIPE,
        text=True,
        errors="surrogateescape",
    ).stdout
    return [(line[2:], line[0] == "d") for line in picks.splitlines() if line[1:2] == " "] or None


def folder_of(picked, where):
    """The one folder to copy to, out of yazi's picks: a file stands for its folder."""
    if len(picked) > 1:
        complain("Pick one folder to copy to, not several.")
        return None
    path, is_dir = picked[0]
    path = path if is_dir else where.dirname(path)
    note("To", path)
    return path


# ---------------------------------------------------------------- copying


def plan_copy(name, machine):
    """Ask where the copy goes from and to, and return the scp command as a list."""
    sending = pick(
        "Direction",
        [(f"Send to {name}", "from this computer"), (f"Fetch from {name}", "to this computer")],
    ) == 0

    # Whatever is copied keeps its name, so the place to copy to is always a folder.
    # Copying the same thing there again replaces the old copy, instead of nesting it.
    # Each path is picked in yazi where it can be, and typed where it cannot.
    hint = None
    if sending:
        picked = browse_here(os.getcwd())
        if picked:
            note("From", *(path for path, _ in picked))
        else:
            source = ask_local("From (on this computer, Tab completes)", check=exists)
            picked = [(source, os.path.isdir(source))]
            hint = f"{source} is {'a folder' if picked[0][1] else 'a file'} on this computer"
        there = browse_there(name, machine, machine["remote_dir"])
        target = (there and folder_of(there, posixpath)) or ask(
            f"To (a folder on {name})", default=machine["remote_dir"]
        )
    else:
        picked = browse_there(name, machine, machine["remote_dir"])
        if picked:
            note("From", *(path for path, _ in picked))
        else:
            source = ask(f"From (on {name})")
            picked = [(source, None)]  # only a login to the machine could tell, so ask
            hint = f"only {name} can say whether {source} is a folder or a file"
        here = browse_here(os.getcwd())
        target = (here and folder_of(here, os.path)) or ask_local(
            "To (a folder on this computer, Tab completes)", default=".", check=is_folder
        )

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
    return command


def copy(name, machine, dry_run):
    print(paint(f"Machine: {name}", 2))
    command = plan_copy(name, machine)
    print(paint(shlex.join(command), 32))
    if dry_run:
        return 0
    if not confirm("Run it?", default=True):
        print(paint("Not run.", 2))
        return 0
    try:
        return subprocess.run(command).returncode
    except FileNotFoundError:
        sys.exit("copyto: scp is not installed (on Ubuntu: sudo apt install openssh-client)")


# ---------------------------------------------------------------- commands


def cmd_add(_):
    machines = load_machines()
    while True:
        name = ask("Short name for the machine (e.g. pi, nas, work)")
        taken = name in COMMANDS or name in machines
        if not taken and not any(c.isspace() for c in name):
            break
        complain("That name is taken; pick one word that is not a copyto command.")
    machine = {
        "host": ask("Host name or IP address"),
        "user": ask("Username", default=getpass.getuser()),
    }
    while True:
        try:
            machine["port"] = int(ask("SSH port", default="22"))
            break
        except ValueError:
            complain("The port is a number, such as 22.")
    machine["key"] = ask("SSH key file", default="", paths=True) or None
    machine["remote_dir"] = ask("Folder to copy into by default (on the machine)", default="~")

    machines[name] = machine
    save_machines(machines)
    print(f"Saved {name}.")

    if confirm(f"Test the connection to {name} now?", default=True):
        print(paint("(ssh may ask for your password, and whether to trust the machine)", 2))
        test = ["ssh", "-p", str(machine["port"]), "-o", "ConnectTimeout=10"]
        if machine["key"]:
            test += ["-i", os.path.expanduser(machine["key"])]
        if subprocess.run(test + [address(machine), "true"]).returncode == 0:
            print(paint(f"Connected to {name}.", 32))
        else:
            complain(f"Could not connect to {name}. Change the details with `copyto edit`.")


def cmd_list(_):
    machines = load_machines()
    if not machines:
        print("No machines saved yet. Add one with `copyto add`.")
        return
    names = sorted(machines)
    for name in names:
        print(f"{name:<{max(map(len, names))}}  {describe(machines[name])}")


def cmd_rm(args):
    machines = load_machines()
    if not args:
        sys.exit("usage: copyto rm <machine>   (see `copyto list`)")
    if args[0] not in machines:
        sys.exit(f"copyto: no machine called '{args[0]}' (see `copyto list`)")
    del machines[args[0]]
    save_machines(machines)
    print(f"Removed {args[0]}.")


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


COMMANDS = {"add": cmd_add, "list": cmd_list, "rm": cmd_rm, "edit": cmd_edit, "help": cmd_help}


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
    if len(words) > 1:
        sys.exit("usage: copyto [<machine>] [-n | --dry-run]")

    machines = load_machines()
    name = words[0] if words else None
    if name is not None and name not in machines:
        sys.exit(f"copyto: no machine called '{name}' (see `copyto list`)")
    if not machines:
        print("No machines saved yet.")
        if not confirm("Add one now?", default=True):
            return 0
        cmd_add([])
        machines = load_machines()
    names = sorted(machines)
    if name is None:
        name = names[choose("Machine", [(n, describe(machines[n])) for n in names])]
    return copy(name, machines[name], dry_run)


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
