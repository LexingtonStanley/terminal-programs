#!/usr/bin/env python3
"""The menu for terminal-programs: every small program in programs/, grouped by what
it is for, with each program's own commands one step further in. It is installed
under a name you choose; install.sh asks. See HELP for how it is used.
"""

import json
import os
import re
import select
import shutil
import subprocess
import sys
import tarfile
import tempfile
import termios
import urllib.request

ROOT = os.path.dirname(os.path.realpath(__file__))
PROGRAMS = os.path.join(ROOT, "programs")
SETTINGS = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "terminal-programs",
    "install.json",
)
SOURCE = os.environ.get(
    "TP_SOURCE",
    "https://codeload.github.com/LexingtonStanley/terminal-programs/tar.gz/refs/heads/main",
)
DEFAULT_NAME = "tp"
COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
COMMANDS = ("list", "update", "name", "help", "install")
HELP = """\
{menu}                  open the menu; type to narrow it down
{menu} <program> ...    run a program, as typing <program> ... does
{menu} list             show every program and its commands
{menu} update           get the newest programs
{menu} name <new>       call the menu <new> instead
{menu} help             show this help

Each program also runs on its own, by its own name. The programs live in
{root}."""


class Cancelled(Exception):
    """The user backed out of a question."""


def paint(text, *codes):
    return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m" if COLOUR else text


def complain(text):
    print(paint(text, 31), file=sys.stderr)


# ---------------------------------------------------------------- the programs
#
# A program is a folder in programs/ holding the program itself and a program.json:
#
#   {"category": "Files",
#    "summary": "Copy or move files here, or to, from and between your machines",
#    "file": "copyto.py",                    (optional: <folder name>.py)
#    "actions": [{"label": "Add a machine", "args": ["add"]}, ...]}
#
# The folder's name is the program's command. The first action is what choosing the
# program does; with no actions, it is the program run on its own.


def load_programs():
    """Every program, as dicts of name, path, category, summary and actions, in order."""
    found = []
    for name in sorted(os.listdir(PROGRAMS)) if os.path.isdir(PROGRAMS) else []:
        folder = os.path.join(PROGRAMS, name)
        if name.startswith((".", "_")) or not os.path.isdir(folder):
            continue
        try:
            with open(os.path.join(folder, "program.json"), encoding="utf-8") as file:
                about = json.load(file)
            program = {
                "name": name,
                "path": os.path.join(folder, about.get("file") or f"{name}.py"),
                "category": about["category"],
                "summary": about["summary"],
                "actions": [
                    {"label": action["label"], "args": list(action.get("args", []))}
                    for action in about.get("actions") or [{"label": "Open", "args": []}]
                ],
            }
        except (OSError, ValueError, KeyError, TypeError) as error:
            complain(f"{name}: its program.json cannot be read ({error!r}), so it is left out.")
            continue
        if name in COMMANDS:
            complain(f"{name}: that name is one of the menu's own commands, so it is left out.")
            continue
        found.append(program)
    return sorted(found, key=lambda program: (program["category"].lower(), program["name"]))


def by_name(programs):
    return {program["name"]: program for program in programs}


def command_line(program, action):
    """An action as you would type it."""
    return " ".join([program["name"], *action["args"]])


def run(program, args):
    """Become the program: what it prints and asks is between it and you."""
    try:
        os.execv(program["path"], [program["name"], *args])
    except OSError as error:
        sys.exit(f"{program['name']}: cannot be started ({error.strerror}): {program['path']}")


# ---------------------------------------------------------------- the menu


PENDING = b""  # keys that arrived together, waiting to be read one at a time
ARROWS = {b"\x1b[A": "up", b"\x1b[B": "down", b"\x1bOA": "up", b"\x1bOB": "down"}


def read_key(fd):
    """One key press: 'up', 'down', 'enter', 'esc', 'backspace', 'other', or the
    character typed. Keys typed faster than they are read come out one by one."""
    global PENDING
    if not PENDING:
        PENDING = os.read(fd, 64)
    # An arrow sends ESC and two more bytes at once; the Esc key sends ESC alone.
    if PENDING == b"\x1b" and select.select([fd], [], [], 0.05)[0]:
        PENDING += os.read(fd, 64)
    for sequence, name in ARROWS.items():
        if PENDING.startswith(sequence):
            PENDING = PENDING[len(sequence):]
            return name
    if PENDING[:2] in (b"\x1b[", b"\x1bO"):  # some other key's sequence: skip all of it
        end = 2
        while end < len(PENDING) and not (0x40 <= PENDING[end] <= 0x7E):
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
    names = {"\r": "enter", "\n": "enter", "\x7f": "backspace", "\x08": "backspace", "\x1b": "esc"}
    if key == "\x03":
        raise KeyboardInterrupt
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


def choose(heading, sections, filtering=False):
    """Offer the options in `sections`, a list of (title, [(label, note, value)]), and
    return the value picked. Up and down move, Enter picks, and Esc or q backs out.
    With `filtering`, typing narrows the options to those that mention what is typed."""
    if not sys.stdin.isatty():
        raise Cancelled
    fd, out = sys.stdin.fileno(), sys.stdout
    saved = termios.tcgetattr(fd)
    quiet = list(saved)
    quiet[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
    typed, index, first, shown = "", 0, 0, 0
    width = max(len(label) for _, options in sections for label, _, _ in options)

    def matching():
        rows = []  # (text, value or None) for each line under the heading
        for title, options in sections:
            kept = [o for o in options if typed.lower() in f"{title} {o[0]} {o[1]}".lower()]
            if kept and title:
                rows.append((paint(title, 1, 2), None))
            rows += [(option, option[2]) for option in kept]
        return rows

    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, quiet)
        out.write("\x1b[?25l\x1b[?7l")  # hide the cursor, and cut long lines rather than wrap them
        while True:
            rows = matching()
            picks = [n for n, (_, value) in enumerate(rows) if value is not None]
            index = min(index, max(len(picks) - 1, 0))
            visible = min(len(rows), max(1, shutil.get_terminal_size().lines - 2))
            if picks:
                at = picks[index]
                first = min(max(first, at - visible + 1), at)
                first = 0 if at < visible else first
            out.write(f"\x1b[{shown}F\r" if shown else "")
            title = paint(heading, 1)
            if filtering:
                title += "   " + (paint(typed, 36) + "_" if typed else paint("(type to narrow it down)", 2))
            out.write("\x1b[K" + fit(title) + "\n")
            drawn = 1
            for n in range(first, min(first + visible, len(rows))):
                text, value = rows[n]
                if value is not None:
                    label, note, _ = text
                    if picks and n == picks[index]:
                        text = paint(f"  > {label:<{width}}", 1, 36) + "   " + paint(note, 2)
                    else:
                        text = f"    {label:<{width}}   " + paint(note, 2)
                out.write("\x1b[K" + fit(text) + "\n")
                drawn += 1
            if not picks:
                out.write("\x1b[K" + fit(paint("    nothing matches", 2)) + "\n")
                drawn += 1
            # Rub out what is left of a longer list drawn before.
            for _ in range(drawn, shown):
                out.write("\x1b[K\n")
            if shown > drawn:
                out.write(f"\x1b[{shown - drawn}A")
            shown = drawn
            out.flush()

            key = read_key(fd)
            if key == "enter" and picks:
                return rows[picks[index]][1]
            if key == "esc" and typed:
                typed, index = "", 0
            elif key == "esc" or (key == "q" and not typed):
                raise Cancelled
            elif key == "up" and picks:
                index = (index - 1) % len(picks)
            elif key == "down" and picks:
                index = (index + 1) % len(picks)
            elif key == "backspace":
                typed, index = typed[:-1], 0
            elif filtering and len(key) == 1 and key.isprintable():
                typed, index = typed + key, 0
    finally:
        if shown:
            out.write(f"\x1b[{shown}F\r" + "\x1b[K\n" * shown + f"\x1b[{shown}A\r")
        out.write("\x1b[?7h\x1b[?25h")
        out.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def menu_name():
    return os.path.basename(sys.argv[0]) if not sys.argv[0].endswith(".py") else "hub.py"


def open_menu(programs):
    """The programs, then the chosen one's commands; Esc goes back a step."""
    if not programs:
        sys.exit("No programs found in " + PROGRAMS)
    if not sys.stdin.isatty():
        return cmd_list([])
    sections, categories = [], []
    for program in programs:
        if program["category"] not in categories:
            categories.append(program["category"])
            sections.append((program["category"], []))
        sections[-1][1].append((program["name"], program["summary"], program))
    sections.append(("", [("Update", "get the newest programs", "update")]))
    while True:
        picked = choose(menu_name(), sections, filtering=True)
        if picked == "update":
            return cmd_update([])
        if len(picked["actions"]) == 1:
            return run(picked, picked["actions"][0]["args"])
        actions = [(a["label"], command_line(picked, a), a) for a in picked["actions"]]
        try:
            action = choose(f"{picked['name']}   {paint(picked['summary'], 2)}", [("", actions)])
        except Cancelled:
            continue  # back to the programs
        return run(picked, action["args"])


# ---------------------------------------------------------------- installing


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return {}


def save_settings(settings):
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    with open(SETTINGS + ".tmp", "w", encoding="utf-8") as file:
        json.dump(settings, file, indent=2)
        file.write("\n")
    os.replace(SETTINGS + ".tmp", SETTINGS)


def marked_as(path):
    """The program a standalone copy at `path` says it is, from its marker line."""
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            head = file.read(4096)
    except OSError:
        return None
    for line in head.splitlines():
        if line.startswith("# terminal-programs: "):
            return line.split(":", 1)[1].strip()
    return None


def place_link(target, link, name, force=False):
    """Point `link` at `target`. Something else already there is left alone unless it
    is a broken link, a link into an older layout of this folder, a standalone copy of
    the same program, or `force` is given. Returns what happened, for the record."""
    if os.path.islink(link):
        if os.path.realpath(link) == os.path.realpath(target):
            return "already there"
        pointed = os.path.realpath(link)
        ours = pointed.startswith(ROOT + os.sep) or not os.path.exists(link)
        if not (ours or force):
            return f"left alone: it points to {pointed}"
    elif os.path.exists(link):
        if not (force or marked_as(link) == name):
            return "left alone: a file that is not one of these programs is there"
    os.makedirs(os.path.dirname(link), exist_ok=True)
    temporary = f"{link}.tp-{os.getpid()}"
    os.symlink(target, temporary)
    os.replace(temporary, link)
    return "linked"


def link_programs(bin_dir, force=False, quiet=False):
    """Put each program's command in `bin_dir`. Returns False if any was left alone."""
    fine = True
    for program in load_programs():
        os.chmod(program["path"], os.stat(program["path"]).st_mode | 0o111)
        done = place_link(program["path"], os.path.join(bin_dir, program["name"]),
                          program["name"], force)
        fine = fine and not done.startswith("left alone")
        if not quiet or done.startswith("left alone"):
            print(f"  {program['name']:<12} {done}")
    return fine


def taken_by_another(name):
    """Whether typing `name` already runs something that is not this menu."""
    found = shutil.which(name)
    return found is not None and os.path.realpath(found) != os.path.realpath(__file__)


def ask_line(question, default):
    """Read an answer from the terminal, even when stdin is the install script."""
    try:
        terminal = sys.stdin if sys.stdin.isatty() else open("/dev/tty", encoding="utf-8")
    except OSError:
        return default
    print(f"{question} [{default}] ", end="", flush=True)
    answer = terminal.readline()
    if not answer:
        return default
    return answer.strip() or default


def valid_name(name, bin_dir, programs):
    if not name or any(c.isspace() or c == "/" for c in name):
        return "One word, please."
    if name in by_name(programs):
        return f"{name} is one of the programs; pick another name for the menu."
    if taken_by_another(name):
        return f"{name} already runs {shutil.which(name)}; pick another name."
    return None


def cmd_install(args):
    """install [--name NAME] [--bin DIR] [--force]: link the menu and every program."""
    settings = load_settings()
    name, bin_dir, force = None, settings.get("bin") or os.path.expanduser("~/.local/bin"), False
    while args:
        word = args.pop(0)
        if word == "--name" and args:
            name = args.pop(0)
        elif word == "--bin" and args:
            bin_dir = os.path.abspath(os.path.expanduser(args.pop(0)))
        elif word == "--force":
            force = True
        else:
            sys.exit("usage: hub.py install [--name NAME] [--bin DIR] [--force]")
    programs = load_programs()
    while True:
        if name is None:
            name = ask_line("What do you want to type to open the menu?",
                            settings.get("name") or DEFAULT_NAME)
        problem = valid_name(name, bin_dir, programs)
        if not problem:
            break
        complain(problem)
        if not (sys.stdin.isatty() or os.path.exists("/dev/tty")):
            return 1
        name = None
    old = settings.get("name")
    print(f"Installing from {ROOT}")
    print(f"  {name:<12} {place_link(os.path.realpath(__file__), os.path.join(bin_dir, name), 'hub', True)}"
          "   (the menu)")
    if old and old != name and os.path.realpath(os.path.join(settings.get("bin", bin_dir), old)) \
            == os.path.realpath(__file__):
        os.remove(os.path.join(settings.get("bin", bin_dir), old))
        print(f"  {old:<12} removed (the menu's old name)")
    fine = link_programs(bin_dir, force)
    save_settings({"name": name, "bin": bin_dir, "root": ROOT})
    if bin_dir not in os.environ.get("PATH", "").split(os.pathsep):
        print(paint(f"{bin_dir} is not on your PATH; add it to use these commands.", 33))
    print(f"Done. Type {paint(name, 1)} to open the menu.")
    if not fine:
        print("Anything left alone can be replaced with: "
              f"{os.path.join(ROOT, 'hub.py')} install --force")
    return 0


def cmd_name(args):
    if len(args) != 1:
        sys.exit("usage: <menu> name <new name>")
    return cmd_install(["--name", args[0]])


def cmd_update(_):
    """Get the newest programs: git pull in a clone, or a fresh download otherwise."""
    settings = load_settings()
    if os.path.isdir(os.path.join(ROOT, ".git")):
        print(f"Updating {ROOT} with git")
        if subprocess.run(["git", "-C", ROOT, "pull", "--ff-only"]).returncode:
            complain("git could not update it; see above.")
            return 1
    else:
        print(f"Downloading the newest programs into {ROOT}")
        parent = os.path.dirname(ROOT)
        with tempfile.TemporaryDirectory(dir=parent, prefix=".tp-update-") as work:
            archive = os.path.join(work, "source.tar.gz")
            try:
                with urllib.request.urlopen(SOURCE, timeout=60) as answer, open(archive, "wb") as file:
                    shutil.copyfileobj(answer, file)
                with tarfile.open(archive) as tar:
                    if hasattr(tarfile, "data_filter"):
                        tar.extractall(work, filter="data")
                    else:
                        tar.extractall(work)
            except (OSError, tarfile.TarError) as error:
                complain(f"Could not download the programs ({error}).")
                return 1
            unpacked = [d for d in os.listdir(work) if os.path.isdir(os.path.join(work, d))]
            if len(unpacked) != 1 or not os.path.exists(os.path.join(work, unpacked[0], "hub.py")):
                complain("The download does not look like terminal-programs; nothing changed.")
                return 1
            old = os.path.join(work, "old")
            os.rename(ROOT, old)
            try:
                os.rename(os.path.join(work, unpacked[0]), ROOT)
            except OSError:
                os.rename(old, ROOT)  # put it back as it was
                raise
    bin_dir = settings.get("bin") or os.path.expanduser("~/.local/bin")
    print("Commands:")
    link_programs(bin_dir, quiet=False)
    print(paint("Up to date.", 32))
    return 0


def cmd_list(_):
    programs = load_programs()
    category = None
    for program in programs:
        if program["category"] != category:
            category = program["category"]
            print(("\n" if category and program is not programs[0] else "") + paint(category, 1))
        print(f"  {program['name']:<10} {program['summary']}")
        if len(program["actions"]) > 1:
            for action in program["actions"]:
                print(paint(f"      {command_line(program, action):<24} {action['label']}", 2))
    return 0


def cmd_help(_):
    menu = menu_name()
    lines = HELP.format(menu=menu, root=PROGRAMS).splitlines()
    width = max(len(line.split("   ")[0]) for line in lines if line.startswith(menu))
    for line in lines:
        if line.startswith(menu):  # line the explanations up, whatever the name's length
            words, _, about = line.partition("   ")
            line = f"{words:<{width}}   {about.strip()}"
        print(line)
    return 0


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        return cmd_help([])
    own = {"list": cmd_list, "update": cmd_update, "name": cmd_name, "help": cmd_help,
           "install": cmd_install}
    if argv and argv[0] in own:
        return own[argv[0]](argv[1:])
    programs = load_programs()
    if argv:
        program = by_name(programs).get(argv[0])
        if program is None:
            sys.exit(f"{menu_name()}: no program called '{argv[0]}' (see `{menu_name()} list`)")
        return run(program, argv[1:])
    return open_menu(programs)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
