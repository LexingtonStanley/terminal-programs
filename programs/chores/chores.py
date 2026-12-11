#!/usr/bin/env python3
# terminal-programs: chores   (https://github.com/LexingtonStanley/terminal-programs)
"""chores - have this computer do things by itself: run a command or script, give an
agent a job, or remind you of something, at set times, every so often, or once.

    chores                  open the menu
    chores list             every chore here: when each runs next, how its last run went
    chores add [command | agent | reminder]
                            set up a new chore: asks what it does and when
    chores run <chore>      run it now and show what it printed
    chores show <chore>     what it does, when, and what its last run printed
    chores change <chore>   change when it runs, what it does, or whether it tells you
    chores pause <chore>    stop it running for now      chores resume <chore>  start it again
    chores remove <chore>   remove it for good
    chores on <machine> [<command>]
                            the same on another of your machines (the ones copyto knows)
    chores help             show this help

Times can be typed as you would say them (18:30, tomorrow 9am, fri 9:00, in 20 min),
or in cron's style (*/15 9-17 * * 1-5) or systemd's (Mon..Fri *-*-* 08:30).

Each chore is a systemd timer in your own account, so no password is needed. A run
missed while the computer was off or asleep happens as soon as it is back, and what
each run printed is kept for `chores show`. Your crontab and your other timers are
listed too, so everything that runs by itself is in one place.
"""

import datetime
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios

try:
    import readline
except ImportError:  # builds without readline still work, minus Tab completion
    readline = None

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
HOME = os.path.expanduser("~")
CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
UNITS = os.path.join(CONFIG, "systemd", "user")  # where systemd looks for your own units
STAMPS = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share"),
                      "systemd", "timers")  # when each timer last ran, for catching up
COPYTO = os.path.join(CONFIG, "copyto", "machines.json")
PREFIX = "chores-"  # every unit chores makes is called chores-<chore>.timer / .service
SHOWN_LINES = 40  # of a run's output, the last this many are shown

# Agents that can be given one job and finish: command, name, what goes before the job.
AGENTS = [
    ("claude", "Claude Code", ["-p"]),
    ("codex", "Codex", ["exec"]),
    ("opencode", "OpenCode", ["run"]),
    ("pi", "pi", ["-p"]),
]
EVERY = [  # label, systemd calendar, how it reads
    ("Every 5 minutes", "*:0/5", "every 5 minutes"),
    ("Every 10 minutes", "*:0/10", "every 10 minutes"),
    ("Every 15 minutes", "*:0/15", "every 15 minutes"),
    ("Every 30 minutes", "*:0/30", "every 30 minutes"),
    ("Every hour", "*:00", "every hour"),
    ("Every 2 hours", "0/2:00", "every 2 hours"),
    ("Every 3 hours", "0/3:00", "every 3 hours"),
    ("Every 6 hours", "0/6:00", "every 6 hours"),
    ("Every 12 hours", "0/12:00", "every 12 hours"),
]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
TELL = {
    "failed": "if it fails",
    "always": "each time it finishes",
    "never": "never",
}
KINDS = {"command": "Run a command or script", "agent": "Give an agent a job", "reminder": "Remind me"}
# Words a command line can start with that are not programs on the PATH.
SHELL_WORDS = {"cd", ".", "source", "export", "set", "test", "[", "echo", "printf", "true",
               "false", "exec", "if", "for", "while", "until", "case", "{", "(", "!", "eval",
               "command", "type", "umask", "ulimit", "sleep", "env", "nice", "timeout"}


class Cancelled(Exception):
    """The user backed out of a question."""


class Trouble(Exception):
    """Something could not be done; the message says why."""


# ---------------------------------------------------------------- talking to the user


def paint(text, *codes):
    return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m" if COLOUR else text


def complain(text):
    print(paint(text, 31), file=sys.stderr)


def note(heading, *answers, width=7):
    """One labelled line: the label dim, the answer after it, lined up with the others."""
    lead = " " * (width + 3)
    print(f"  {paint(heading.ljust(width), 2)} " + f"\n{lead}".join(answers))


def tidy(path):
    """A path as it is easiest to read: ~ for the home folder."""
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + os.sep) else path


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
    names = {"\r": "enter", "\n": "enter", "\x7f": "backspace", "\x08": "backspace", "\x1b": "esc"}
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


def choose(heading, sections, filtering=False, default=None, hotkeys=None):
    """Offer the options in `sections`, a list of (title, [(label, note, value)]), and
    return the value picked. Up and down move, Enter picks, Esc or q backs out. With
    `filtering`, typing narrows the options to those that mention what is typed;
    `hotkeys` maps a typed character to a value, to answer in one key."""
    if not sys.stdin.isatty():
        raise Cancelled
    fd, out = sys.stdin.fileno(), sys.stdout
    saved = termios.tcgetattr(fd)
    quiet = list(saved)
    quiet[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
    typed, index, first, shown = "", 0, 0, 0
    width = min(36, max(len(label) for _, options in sections for label, _, _ in options))
    values = [o[2] for _, options in sections for o in options]
    if default in values:
        index = values.index(default)

    def rows_now():
        rows = []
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
            rows = rows_now()
            picks = [n for n, (_, value) in enumerate(rows) if value is not None]
            index = min(index, max(len(picks) - 1, 0))
            visible = min(len(rows), max(1, shutil.get_terminal_size().lines - 2))
            if picks:
                at = picks[index]
                first = 0 if at < visible else min(max(first, at - visible + 1), at)
            out.write(f"\x1b[{shown}F\r" if shown else "")
            title = paint(heading, 1)
            if filtering:
                title += "   " + (paint(typed, 36) + "_" if typed else paint("(type to narrow it down)", 2))
            out.write("\x1b[K" + fit(title) + "\n")
            drawn = 1
            room = max(10, shutil.get_terminal_size().columns - width - 9)
            for n in range(first, min(first + visible, len(rows))):
                text, value = rows[n]
                if value is not None:
                    label, note_text, _ = text
                    label = label if len(label) <= width else label[:width - 1] + "…"
                    note_text = note_text if len(note_text) <= room else note_text[:room - 1] + "…"
                    if picks and n == picks[index]:
                        text = paint(f"  > {label:<{width}}", 1, 36) + "   " + paint(note_text, 2)
                    else:
                        text = f"    {label:<{width}}   " + paint(note_text, 2)
                out.write("\x1b[K" + fit(text) + "\n")
                drawn += 1
            if not picks:
                out.write("\x1b[K" + fit(paint("    nothing matches", 2)) + "\n")
                drawn += 1
            for _ in range(drawn, shown):  # rub out the rest of a longer list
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
            elif hotkeys and key in hotkeys:
                return hotkeys[key]
            elif filtering and len(key) == 1 and key.isprintable():
                typed, index = typed + key, 0
    finally:
        if shown:
            out.write(f"\x1b[{shown}F\r" + "\x1b[K\n" * shown + f"\x1b[{shown}A\r")
        out.write("\x1b[?7h\x1b[?25h")
        out.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def confirm(heading, default=True):
    options = [("Yes", "", True), ("No", "", False)]
    return choose(heading, [("", options)], default=default, hotkeys={"y": True, "n": False})


def _complete_path(text, state):
    """Readline completer for paths on this computer; ~ is accepted for the home folder."""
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
        for name in names if name.startswith(partial))
    return tidy(matches[state]) if state < len(matches) else None


def ask(question, default=None, paths=False, prefill=None):
    """Ask for one line; Enter on its own accepts `default`. `prefill` puts text on
    the line already, to be changed rather than typed again."""
    if not sys.stdin.isatty():
        raise Cancelled
    if readline:
        readline.set_completer(_complete_path if paths else (lambda text, state: None))
        readline.set_startup_hook((lambda: readline.insert_text(prefill)) if prefill else None)
    hint = paint(f" [{default}]", 2) if default else ""
    try:
        while True:
            try:
                answer = input(paint(question, 36) + hint + " ").strip()
            except EOFError:
                raise Cancelled from None
            if answer or default:
                return answer or default
    finally:
        if readline:
            readline.set_startup_hook(None)


def ask_folder(question, default):
    while True:
        folder = os.path.abspath(os.path.expanduser(ask(question, tidy(default), paths=True)))
        if os.path.isdir(folder):
            return folder
        complain(f"There is no folder called {tidy(folder)} here.")


# ---------------------------------------------------------------- times


def parse_time(text):
    """'9', '09:30', '9.30pm', '9am' as (hour, minute); None when it is not a time."""
    found = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?", text.strip().lower())
    if not found:
        return None
    hour, minute, half = int(found[1]), int(found[2] or 0), found[3]
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "pm" else 0)
    return (hour, minute) if hour < 24 and minute < 60 else None


def parse_times(text):
    """'9:00, 17:30' as ['09:00', '17:30']; None when one of them is not a time."""
    times = []
    for piece in text.replace(" and ", ",").split(","):
        if piece.strip():
            found = parse_time(piece)
            if found is None:
                return None
            times.append(f"{found[0]:02}:{found[1]:02}")
    return sorted(set(times)) or None


def parse_moment(text, now):
    """A day and time as typed ('18:30', 'tomorrow 9am', 'fri 9:00', 'in 20 min',
    '24/12 18:00', '2026-12-24 18:00') as a datetime; None when it cannot be read.
    A day without a time means 09:00 that day; a time without a day, the next time
    the clock shows it."""
    text = re.sub(r"\s+(am|pm)\b", r"\1", text.strip().lower())
    found = re.fullmatch(r"in\s+(\d+)\s*(m|mins?|minutes?|h|hrs?|hours?|d|days?)", text)
    if found:
        amount, unit = int(found[1]), found[2][0]
        step = {"m": datetime.timedelta(minutes=amount), "h": datetime.timedelta(hours=amount),
                "d": datetime.timedelta(days=amount)}[unit]
        return (now + step).replace(second=0, microsecond=0)
    words = text.split()
    if not 1 <= len(words) <= 2:
        return None
    clock = parse_time(words[-1])
    day_word = words[0] if len(words) == 2 or clock is None else None
    if len(words) == 2 and clock is None:
        return None
    hour, minute = clock or (9, 0)
    today = now.date()
    if day_word is None:  # a time alone: today, or tomorrow once it has gone
        moment = datetime.datetime.combine(today, datetime.time(hour, minute))
        return moment if moment > now else moment + datetime.timedelta(days=1)
    day = None
    if day_word == "today":
        day = today
    elif day_word in ("tomorrow", "tmrw", "tmr"):
        day = today + datetime.timedelta(days=1)
    else:
        for number, name in enumerate(DAYS):
            if len(day_word) >= 3 and name.lower().startswith(day_word):
                ahead = (number - today.weekday()) % 7
                day = today + datetime.timedelta(days=ahead)
                if ahead == 0 and datetime.datetime.combine(day, datetime.time(hour, minute)) <= now:
                    day += datetime.timedelta(days=7)
                break
    if day is None:
        try:
            if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", day_word):
                day = datetime.date(*map(int, day_word.split("-")))
            elif re.fullmatch(r"\d{1,2}/\d{1,2}(/\d{2,4})?", day_word):
                parts = [int(part) for part in day_word.split("/")]
                year = parts[2] if len(parts) == 3 else today.year
                year += 2000 if year < 100 else 0
                day = datetime.date(year, parts[1], parts[0])
                if len(parts) == 2 and datetime.datetime.combine(day, datetime.time(hour, minute)) <= now:
                    day = day.replace(year=year + 1)
        except ValueError:
            return None
    return datetime.datetime.combine(day, datetime.time(hour, minute)) if day else None


CRON_SPECIAL = {"@yearly": "yearly", "@annually": "yearly", "@monthly": "monthly",
                "@weekly": "weekly", "@daily": "daily", "@midnight": "daily", "@hourly": "hourly"}
CRON_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def cron_to_calendar(text):
    """A cron schedule ('*/15 9-17 * * 1-5', '@daily') in systemd's words
    ('Mon..Fri *-*-* 09..17:00/15:00'); None when systemd has no way to say it."""
    words = text.split()
    if len(words) == 1 and words[0].lower() in CRON_SPECIAL:
        return CRON_SPECIAL[words[0].lower()]
    if len(words) != 5:
        return None
    minute, hour, day, month, weekday = words

    def field(text, start):
        parts = []
        for part in text.split(","):
            base, _, step = part.partition("/")
            if step and not step.isdigit():
                return None
            if base == "*":
                base = f"{start:02}" if step else "*"
            elif re.fullmatch(r"\d+-\d+", base):
                low, high = base.split("-")
                base = f"{int(low):02}..{int(high):02}"
            elif base.isdigit():
                base = f"{int(base):02}"
            else:
                return None
            parts.append(base + (f"/{step}" if step else ""))
        return ",".join(parts)

    def weekdays(text):
        names = {name.lower(): n for n, name in enumerate(CRON_DAYS)}
        parts = []
        for part in text.lower().split(","):
            ends = part.split("-")
            numbers = [int(end) if end.isdigit() else names.get(end[:3]) for end in ends]
            if len(ends) > 2 or any(n is None or n > 7 for n in numbers):
                return None
            if len(numbers) == 2 and numbers[0] > numbers[1] and numbers[1] != 0:
                return None
            if len(numbers) == 2 and numbers[1] in (0, 7) and numbers[0] != 0:
                numbers[1] = 7  # Mon..Sun
            parts.append("..".join(CRON_DAYS[n] for n in numbers))
        return ",".join(parts)

    if day != "*" and weekday != "*":
        return None  # cron runs on either; systemd would need both
    fields = [field(minute, 0), field(hour, 0), field(day, 1), field(month, 1)]
    days = "" if weekday == "*" else weekdays(weekday)
    if None in fields or days is None:
        return None
    minute, hour, day, month = fields
    return f"{days + ' ' if days else ''}*-{month}-{day} {hour}:{minute}:00"


def shown_time(moment, now):
    """A moment as it is easiest to read from `now`: 'today at 08:30', 'Monday at 09:00'."""
    days = (moment.date() - now.date()).days
    clock = moment.strftime("%H:%M")
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if days == -1:
        return f"yesterday at {clock}"
    if 1 < days < 7:
        return f"{moment:%A} at {clock}"
    text = f"{moment:%a} {moment.day} {moment:%b}"
    return f"{text} {moment.year} at {clock}" if moment.year != now.year else f"{text} at {clock}"


def span(seconds):
    seconds = int(max(seconds, 0))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}min" if minutes and hours < 6 else f"{hours}h"
    days = hours // 24
    return "1 day" if days == 1 else f"{days} days"


def soon(moment, now):
    """When a coming run is: 'in 5 min', 'at 18:30', 'tomorrow at 09:00'."""
    if (moment - now).total_seconds() < 3600:
        return "in " + span((moment - now).total_seconds())
    if moment.date() == now.date():
        return f"at {moment:%H:%M}"
    return shown_time(moment, now)


def ago(moment, now):
    seconds = (now - moment).total_seconds()
    return "just now" if seconds < 60 else span(seconds) + " ago"


def from_unix(text):
    """'@1765443600' (systemctl show --timestamp=unix) as a datetime, None when empty."""
    try:
        return datetime.datetime.fromtimestamp(int(text.lstrip("@"))) if text.strip("@ 0") else None
    except ValueError:
        return None


def next_runs(calendars, count=3):
    """When systemd would run `calendars` next: up to `count` datetimes, soonest first.
    Trouble, with what systemd said, when one of them is not a schedule it understands."""
    try:
        done = subprocess.run(["systemd-analyze", "calendar", f"--iterations={count}", *calendars],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise Trouble("systemd-analyze is missing, so the time cannot be checked.") from None
    if done.returncode:
        said = (done.stderr.strip().splitlines() or ["it is not a time systemd understands"])[-1]
        raise Trouble(said.replace("Failed to parse calendar specification", "systemd cannot read"))
    found = []
    for line in done.stdout.splitlines():
        label, _, value = line.strip().partition(": ")
        if label == "Next elapse" or label.startswith("Iteration #"):
            try:
                found.append(datetime.datetime.strptime(" ".join(value.split()[1:3]), "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                pass  # "never": it will not come round again
    return sorted(set(found))[:count]


# ---------------------------------------------------------------- systemd


def systemctl(*args):
    """Run `systemctl --user` and return (status, what it printed)."""
    try:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "systemctl is missing"
    return done.returncode, (done.stdout + done.stderr).strip()


def must(*args):
    code, output = systemctl(*args)
    if code:
        raise Trouble(f"systemctl --user {' '.join(args)} failed: {output}")


def need_systemd():
    if systemctl("show", "-p", "Version")[0]:
        raise Trouble("chores needs systemd's service manager for your account, and it is not "
                      "running here. Chores need a Linux computer that starts with systemd.")


def unit_path(name, ending):
    return os.path.join(UNITS, f"{PREFIX}{name}.{ending}")


def read_unit(path):
    """A unit file's settings as {key: [values]}, all sections together."""
    found = {}
    try:
        with open(path, encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if "=" in line and not line.startswith(("#", ";", "[")):
                    key, value = line.split("=", 1)
                    found.setdefault(key.strip(), []).append(value.strip())
    except OSError:
        return None
    return found


def quoted_for_systemd(text):
    """`text` as one quoted word of a systemd setting, read back exactly as it is: no %
    specifiers, no $ variables."""
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + text + '"'


def shell_line(command):
    """The ExecStart= for a command line, run by sh as typed."""
    return "/bin/sh -c " + quoted_for_systemd(command).replace("$", "$$")


def unquote_systemd(word):
    """quoted_for_systemd() undone."""
    if len(word) >= 2 and word[0] == word[-1] == '"':
        word = word[1:-1]
    return re.sub(r"\\(.)", r"\1", word).replace("%%", "%")


def load_chores():
    """Every chore, from its unit files, as a list of dicts, sorted by name."""
    try:
        files = sorted(os.listdir(UNITS))
    except OSError:
        return []
    chores = []
    for file_name in files:
        if not (file_name.startswith(PREFIX) and file_name.endswith(".timer")):
            continue
        name = file_name[len(PREFIX):-len(".timer")]
        timer = read_unit(os.path.join(UNITS, file_name)) or {}
        service = read_unit(unit_path(name, "service")) or {}
        try:
            about = json.loads(service.get("X-Chores", ["{}"])[-1])
        except ValueError:
            about = {}
        about = about if isinstance(about, dict) else {}
        path = next((unquote_systemd(value)[5:] for value in service.get("Environment", [])
                     if unquote_systemd(value).startswith("PATH=")), None)
        chores.append({
            "name": name,
            "kind": about.get("kind") if about.get("kind") in KINDS else "command",
            "run": about.get("run", ""),
            "folder": about.get("folder") or HOME,
            "when": about.get("when") or ", ".join(timer.get("OnCalendar", [])) or "at start-up",
            "calendars": timer.get("OnCalendar", []),
            "startup": bool(timer.get("OnStartupSec")),
            "once": bool(about.get("once")),
            "tell": about.get("tell") if about.get("tell") in TELL else "never",
            "agent": about.get("agent"),
            "job": about.get("job"),
            "path": path,
        })
    return chores


def tell_line(chore):
    """A command for after each run that says, on the desktop, how it went."""
    if chore["tell"] == "never" or chore["kind"] == "reminder":
        return None
    name = chore["name"]
    failed = (f"notify-send -a chores -u critical {shlex.quote(name + ' failed')} "
              f"{shlex.quote('See what happened: chores show ' + name)}")
    if chore["tell"] == "failed":
        return f'[ "$SERVICE_RESULT" = success ] || {failed}'
    finished = (f"notify-send -a chores {shlex.quote(name + ' finished')} "
                f"{shlex.quote('See what it printed: chores show ' + name)}")
    return f'if [ "$SERVICE_RESULT" = success ]; then {finished}; else {failed}; fi'


def unit_texts(chore):
    """The .service and .timer files for a chore."""
    name = chore["name"]
    header = f"# Made by chores: `chores show {name}` shows it, `chores change {name}` changes it.\n"
    about = {key: chore[key] for key in ("kind", "run", "folder", "when", "once", "tell", "agent", "job")
             if chore.get(key)}
    path = chore.get("path") or os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin"
    service = [
        "[Unit]", f"Description=chores: {name}",
        f"X-Chores={json.dumps(about, ensure_ascii=False)}", "",
        "[Service]", "Type=oneshot",
        f"WorkingDirectory={chore['folder'].replace('%', '%%')}",
        f"Environment={quoted_for_systemd('PATH=' + path)}",
        f"ExecStart={shell_line(chore['run'])}",
    ]
    tell = tell_line(chore)
    if tell:
        service.append(f"ExecStopPost={shell_line(tell)}")
    timer = ["[Unit]", f"Description=chores: {name}", "", "[Timer]"]
    if chore["startup"]:
        timer.append("OnStartupSec=1min")
    else:
        timer += [f"OnCalendar={calendar}" for calendar in chore["calendars"]] + ["Persistent=true"]
    timer += ["AccuracySec=1s", "", "[Install]", "WantedBy=timers.target"]
    return header + "\n".join(service) + "\n", header + "\n".join(timer) + "\n"


def write_units(chore):
    os.makedirs(UNITS, exist_ok=True)
    for ending, text in zip(("service", "timer"), unit_texts(chore)):
        path = unit_path(chore["name"], ending)
        with open(path + ".tmp", "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(path + ".tmp", path)
    must("daemon-reload")


def states(units):
    """What systemd says about `units`, as {unit: {property: value}}."""
    if not units:
        return {}
    code, output = systemctl("show", *units, "--timestamp=unix", "-p",
                             "Id,ActiveState,UnitFileState,Result,ExecMainStatus,"
                             "ExecMainStartTimestamp,ExecMainExitTimestamp,InvocationID,FragmentPath")
    found, current = {}, {}
    for line in output.splitlines() + [""]:
        if line.strip():
            key, _, value = line.partition("=")
            current[key] = value
        elif current:
            found[current.get("Id", "")] = current
            current = {}
    return found


def timers():
    """Every timer systemd has running for you, as {unit: (next, last, unit it starts)}."""
    code, output = systemctl("list-timers", "--all", "--output=json", "--no-pager")
    try:
        listed = json.loads(output) if code == 0 else []
    except ValueError:
        listed = []

    def moment(usec):
        return datetime.datetime.fromtimestamp(usec / 1e6) if isinstance(usec, int) and usec > 0 else None

    return {entry["unit"]: (moment(entry.get("next")), moment(entry.get("last")), entry.get("activates"))
            for entry in listed if isinstance(entry, dict) and entry.get("unit")}


def last_run(service, state):
    """(lines printed, when it started) by the newest run of `service` that the journal
    still has; (None, None) when there is none."""
    try:
        done = subprocess.run(["journalctl", "--user", f"_SYSTEMD_USER_UNIT={service}", "-o", "json",
                               "-n", "2000", "--no-pager"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return None, None
    runs = {}
    for line in done.stdout.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("MESSAGE", "")
        if isinstance(message, list):  # the journal keeps text that is not UTF-8 as bytes
            message = bytes(message).decode("utf-8", "replace")
        run = runs.setdefault(entry.get("_SYSTEMD_INVOCATION_ID", ""), [None, []])
        if run[0] is None:
            run[0] = datetime.datetime.fromtimestamp(int(entry.get("__REALTIME_TIMESTAMP", 0)) / 1e6)
        run[1].append(message)
    newest = state.get("InvocationID")
    started = from_unix(state.get("ExecMainStartTimestamp", ""))
    if newest and started:  # systemd knows the newest run: its lines, or none at all
        return runs.get(newest, [started, []])[1], started
    if runs:  # since the computer started it has not run: the newest the journal has
        when, lines = max(runs.values(), key=lambda run: run[0])
        return lines, when
    return None, None


def how_it_went(state, now):
    """The newest run in a few words: 'ran ok 2h ago', 'failed 5 min ago (status 1)'."""
    if state.get("ActiveState") in ("activating", "active", "deactivating"):
        return "running now"
    started = from_unix(state.get("ExecMainStartTimestamp", ""))
    if not started:
        return "not run yet"
    ended = from_unix(state.get("ExecMainExitTimestamp", "")) or started
    if state.get("Result") == "success":
        return f"ran ok {ago(ended, now)}"
    status = state.get("ExecMainStatus", "")
    detail = f" (status {status})" if status not in ("", "0") else f" ({state.get('Result')})"
    return f"failed {ago(ended, now)}{detail}"


def chore_status(chore, found, listed, now):
    """When a chore runs next and how its last run went, in a few words."""
    timer = found.get(f"{PREFIX}{chore['name']}.timer", {})
    service = found.get(f"{PREFIX}{chore['name']}.service", {})
    upcoming = listed.get(f"{PREFIX}{chore['name']}.timer", (None, None, None))[0]
    if timer.get("UnitFileState") == "disabled":
        coming = "paused"
    elif chore["startup"]:
        coming = "at start-up"
    elif upcoming:
        coming = "next " + soon(upcoming, now)
    elif chore["once"]:
        coming = "done"
    else:
        coming = "not due again"
    return f"{coming} · {how_it_went(service, now)}"


def crontab():
    """Your crontab's lines that run something, as [(schedule, command)]."""
    if not shutil.which("crontab"):
        return []
    done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    found = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        line = line.strip()
        if not line or line.startswith("#") or re.match(r"[A-Za-z_][A-Za-z0-9_]*\s*=", line):
            continue
        words = line.split(None, 1 if line.startswith("@") else 5)
        if len(words) == (2 if line.startswith("@") else 6):
            found.append((" ".join(words[:-1]), words[-1]))
    return found


def short(command):
    """A command line, shorter to read: where its output goes left out, ~ for home."""
    command = re.sub(r"\s*(\d?>>?|&>)\s*(&\d|\S+)", "", command)
    return command.replace(HOME + "/", "~/").strip()


def others(now):
    """What else runs by itself for you: [(label, note, details)]. Timers that came with
    the system are left out: only those with files in your home folder are yours."""
    listed = timers()
    mine = [unit for unit in listed if not unit.startswith(PREFIX)]
    found = states(mine)
    result = []
    for unit in mine:
        if not found.get(unit, {}).get("FragmentPath", "").startswith(HOME + os.sep):
            continue
        upcoming, last, service = listed[unit]
        words = [f"next {soon(upcoming, now)}" if upcoming else "not due again"]
        if last:
            words.append(f"last ran {ago(last, now)}")
        result.append((unit[:-len(".timer")], "timer · " + " · ".join(words),
                       ("timer", unit, service, found[unit].get("FragmentPath"))))
    lines = crontab()
    calendars = [cron_to_calendar(schedule) for schedule, _ in lines]
    comings = {}
    for calendar in set(filter(None, calendars)):
        try:
            comings[calendar] = (next_runs([calendar], 1) or [None])[0]
        except Trouble:
            pass
    for (schedule, command), calendar in zip(lines, calendars):
        upcoming = comings.get(calendar)
        coming = "at start-up" if schedule == "@reboot" else (
            f"next {soon(upcoming, now)}" if upcoming else schedule)
        result.append((short(command), f"cron {schedule} · {coming}", ("cron", schedule, command)))
    return result


# ---------------------------------------------------------------- other machines


def copyto_machines():
    """The machines saved in copyto, but this one: {name: {host, user, port, key}}."""
    try:
        with open(COPYTO, encoding="utf-8") as file:
            saved = json.load(file)["machines"]
        try:
            with open(os.path.join(os.path.dirname(COPYTO), "this"), encoding="utf-8") as file:
                this = file.read().strip()
        except OSError:
            this = None
        return {name: entry for name, entry in saved.items() if name != this and entry.get("host")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def ssh_command(machine, *options):
    """ssh to a machine copyto knows, with its port and key."""
    command = ["ssh", *options]
    if int(machine.get("port") or 22) != 22:
        command += ["-p", str(machine["port"])]
    if machine.get("key"):
        command += ["-i", os.path.abspath(os.path.expanduser(machine["key"]))]
    user = machine.get("user")
    return command + [f"{user}@{machine['host']}" if user else machine["host"]]


THERE = 'PATH="$HOME/.local/bin:$PATH"; '  # where chores is put on a machine, first on its PATH
COPY_THERE = (
    'f="$HOME/.local/bin/chores"; '
    'if [ -e "$f" ] && ! grep -q "terminal-programs: chores" "$f"; then exit 3; fi; '
    'mkdir -p "$HOME/.local/bin" && cat > "$f.new" && chmod 755 "$f.new" && mv "$f.new" "$f"'
)


def cmd_on(args):
    machines = copyto_machines()
    if not args:
        if not machines:
            complain("Which machine? `chores on <machine>`; copyto keeps a list of them (`copyto add`).")
            return 2
        args = [choose("Chores on which machine?", [("", [(name, entry["host"], name)
                                                          for name, entry in machines.items()])])]
    name, rest = args[0], args[1:]
    machine = machines.get(name) or next((entry for entry in machines.values() if entry["host"] == name),
                                         {"host": name})
    has = subprocess.run(ssh_command(machine) + [THERE + "command -v chores"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if has.returncode == 255:
        complain(f"Could not reach {name}: {has.stderr.strip()} (`reach {name}` looks into why)")
        return 1
    if has.returncode:
        if not sys.stdin.isatty():
            complain(f"{name} has no chores yet. Run `chores on {name}` in a terminal to put it there.")
            return 1
        print(f"{name} has no chores yet. It is one file, copied to ~/.local/bin/chores there.")
        if not confirm(f"Copy chores to {name}?"):
            return 0
        with open(os.path.abspath(__file__), "rb") as this:
            copied = subprocess.run(ssh_command(machine) + [COPY_THERE], stdin=this)
        if copied.returncode == 3:
            complain(f"{name} has a different program called chores in ~/.local/bin; it was left alone.")
            return 1
        if copied.returncode:
            complain(f"Copying chores to {name} failed.")
            return 1
    terminal = ["-t"] if sys.stdin.isatty() else []
    command = ssh_command(machine, *terminal) + [THERE + "exec chores " + " ".join(map(shlex.quote, rest))]
    os.execvp(command[0], command)


# ---------------------------------------------------------------- setting chores up


def notifications():
    """Whether this computer can show a note on its desktop, from a chore."""
    return bool(shutil.which("notify-send")) and bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def slug(text):
    words = re.sub(r"[^a-z0-9]+", " ", text.lower()).split()
    return "-".join(words)[:30].strip("-") or "chore"


def free_name(name, taken):
    found, number = name, 2
    while found in taken:
        found, number = f"{name}-{number}", number + 1
    return found


def ask_name(default, taken):
    while True:
        name = slug(ask("Call it what? (you type it to run, change or remove it)", default))
        if name not in taken:
            return name
        complain(f"There is a chore called {name} already.")


def ask_command(current=None):
    """What a command chore runs: (command line, folder it runs in by default, name)."""
    while True:
        run = ask("What should it run? (a script, or a command as you would type it)",
                  paths=True, prefill=current)
        try:
            words = shlex.split(run)
        except ValueError:
            complain("A quote is not closed.")
            continue
        if not words:
            continue
        first = os.path.expanduser(words[0])
        if os.path.isfile(first):
            path = os.path.abspath(first)
            name = os.path.splitext(os.path.basename(path))[0]
            if len(words) == 1:
                run = shlex.quote(path)
                if not os.access(path, os.X_OK):
                    with open(path, "rb") as file:
                        top = file.readline()
                    if top.startswith(b"#!"):
                        run = top[2:].decode(errors="replace").strip() + " " + run
                    else:
                        run = ("python3 " if path.endswith(".py") else "sh ") + run
                return run, os.path.dirname(path), name
            # A path typed with more after it stays as typed: a relative one needs this folder.
            return run, os.path.dirname(path) if os.path.isabs(first) else os.getcwd(), name
        if "=" in words[0] or words[0] in SHELL_WORDS or shutil.which(first):
            return run, os.getcwd(), os.path.basename(words[0]) if "=" not in words[0] else "command"
        complain(f"There is no {words[0]} here: check the spelling, or give the whole path.")
        current = run


def agents_here():
    return [(command, name, flags) for command, name, flags in AGENTS if shutil.which(command)]


def agent_line(agent, job):
    command, _, flags = next(entry for entry in AGENTS if entry[0] == agent)
    return " ".join([command, *flags, shlex.quote(job)])


def ask_agent():
    """(agent, job) for an agent chore."""
    found = agents_here()
    if not found:
        raise Trouble("No agent here: chores knows claude, codex, opencode and pi.")
    if len(found) == 1:
        agent = found[0][0]
        print(f"{paint('Agent:', 2)} {found[0][1]}")
    else:
        agent = choose("Which agent?", [("", [(name, " ".join([command, *flags]), command)
                                              for command, name, flags in found])])
    job = ask("What should it do? (as you would ask it)")
    return agent, job


def ask_when(kind, now):
    """When a chore runs: (systemd calendars, at start-up, how it reads, once)."""
    options = [
        ("Every day", "at a time you choose", "day"),
        ("Weekdays", "Monday to Friday, at a time", "weekdays"),
        ("Every week", "on one day, at a time", "week"),
        ("Every few minutes or hours", "", "every"),
        ("Once", "on a day and at a time you choose", "once"),
        ("When the computer starts", "or when you log in, if nothing of yours was running", "startup"),
        ("Type it in", "cron style (*/5 * * * *) or systemd style (Mon *-*-* 09:00)", "typed"),
    ]
    if kind == "reminder":
        options.insert(0, options.pop(4))
    picked = choose("When should it run?", [("", options)])
    if picked in ("day", "weekdays", "week"):
        day = None
        if picked == "week":
            day = choose("Which day?", [("", [(name, "", name) for name in DAYS])])
        while True:
            times = parse_times(ask("At what time? (several with commas: 9:00, 17:30)", "09:00"))
            if times:
                break
            complain("That is not a time: try 9:00, 17:30 or 6pm.")
        prefix = {"day": "", "weekdays": "Mon..Fri ", "week": f"{(day or '')[:3]} "}[picked]
        said = {"day": "every day", "weekdays": "weekdays", "week": f"every {day}"}[picked]
        return ([f"{prefix}*-*-* {time}:00" for time in times], False,
                f"{said} at {' and '.join(times)}", False)
    if picked == "every":
        label, calendar, said = choose("How often?", [("", [(label, "", (label, calendar, said))
                                                            for label, calendar, said in EVERY])])
        return [calendar], False, said, False
    if picked == "once":
        while True:
            moment = parse_moment(ask("When? (18:30, tomorrow 9am, fri 9:00, in 20 min, 24/12 18:00)",
                                      "tomorrow 9:00"), now)
            if moment is None:
                complain("That is not a time chores can read: try tomorrow 9am, or 24/12 18:00.")
            elif moment <= now:
                complain("That time has gone.")
            else:
                return ([f"{moment:%Y-%m-%d %H:%M}:00"], False, "once, " + shown_time(moment, now), True)
    if picked == "startup":
        return [], True, "at start-up", False
    while True:
        typed = ask("When? (cron: */15 9-17 * * 1-5   systemd: Mon..Fri *-*-* 08:30)")
        cron = typed.startswith("@") or (len(typed.split()) == 5 and ":" not in typed)
        if typed.strip() == "@reboot":
            return [], True, "at start-up", False
        calendar = cron_to_calendar(typed) if cron else typed
        if calendar is None:
            complain("systemd has no way to say that one: write it in systemd's style instead "
                     "(man systemd.time shows how).")
            continue
        try:
            next_runs([calendar], 1)
        except Trouble as trouble:
            complain(str(trouble))
            continue
        return [calendar], False, f"{typed} (cron)" if cron else typed, False


def ask_tell(kind, current=None):
    if kind == "reminder" or not notifications():
        return current or "never"
    default = current or ("always" if kind == "agent" else "failed")
    return choose("Tell you on the desktop?", [("", [
        ("If it fails", "", "failed"),
        ("Each time it finishes", "", "always"),
        ("Never", "", "never"),
    ])], default=default)


def what_it_does(chore):
    if chore["kind"] == "agent":
        name = next((name for command, name, _ in AGENTS if command == chore.get("agent")), "an agent")
        return f"asks {name}: {chore.get('job') or chore['run']}"
    if chore["kind"] == "reminder":
        return f"reminds you: {chore.get('job') or chore['run']}"
    return f"runs {chore['run']}"


def preview(chore, now):
    """What is about to be set up, as it will happen."""
    print()
    note("does", what_it_does(chore))
    if chore["kind"] == "agent":
        note("runs", chore["run"])
    if chore["kind"] != "reminder":
        note("in", tidy(chore["folder"]))
    note("when", chore["when"])
    if not chore["startup"]:
        coming = next_runs(chore["calendars"])
        note("next", ", then ".join(shown_time(moment, now) for moment in coming) or "never: that time has gone")
    if chore["kind"] != "reminder" and (chore["tell"] != "never" or notifications()):
        note("tells", "you " + TELL[chore["tell"]] if chore["tell"] != "never" else "you nothing")
    print()


def check_linger():
    """Offer to let chores run while you are logged out, when they cannot yet."""
    if not shutil.which("loginctl"):
        return
    user = os.environ.get("USER") or os.path.basename(HOME)
    done = subprocess.run(["loginctl", "show-user", user, "-p", "Linger", "--value"],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode or done.stdout.strip() != "no":
        return
    print("Chores here run only while you are logged in. This lets them run all the time:")
    print("  " + paint(f"sudo loginctl enable-linger {user}", 36))
    if confirm("Run it? (it asks for your password)"):
        subprocess.run(["sudo", "loginctl", "enable-linger", user])


def cmd_add(args):
    if not sys.stdin.isatty():
        complain("Setting up a chore asks questions: run `chores add` in a terminal.")
        return 2
    need_systemd()
    now = datetime.datetime.now()
    kinds = [("command", "a script or any command line"), ("agent", "claude, codex, opencode or pi, with a job"),
             ("reminder", "a note on the desktop at the time")]
    if not notifications():
        kinds.pop()
    kind = args[0] if args else choose("What should the chore do?", [("", [
        (KINDS[key], about, key) for key, about in kinds])])
    if kind not in KINDS:
        complain(f"chores add makes a command, an agent or a reminder chore, not '{kind}'.")
        return 2
    if kind == "reminder" and not notifications():
        complain("Reminders show on the desktop, and this computer has none here (or no notify-send).")
        return 1
    chore = {"kind": kind, "tell": "never", "agent": None, "job": None, "path": None}
    if kind == "command":
        chore["run"], folder, default = ask_command()
        chore["folder"] = ask_folder("Run it in which folder?", folder)
    elif kind == "agent":
        chore["agent"], chore["job"] = ask_agent()
        chore["run"] = agent_line(chore["agent"], chore["job"])
        chore["folder"] = ask_folder("Work in which folder?", os.getcwd())
        default = " ".join(chore["job"].split()[:3])
    else:
        chore["job"] = ask("Remind you of what?")
        chore["run"] = f"notify-send -a chores -u critical -- {shlex.quote(chore['job'])}"
        chore["folder"] = HOME
        default = " ".join(chore["job"].split()[:3])
    chore["calendars"], chore["startup"], chore["when"], chore["once"] = ask_when(kind, now)
    chore["tell"] = ask_tell(kind)
    taken = {other["name"] for other in load_chores()}
    chore["name"] = ask_name(free_name(slug(default), taken), taken)
    preview(chore, now)
    if not confirm(f"Set up {chore['name']}?"):
        return 0
    write_units(chore)
    must("enable", "--now", f"{PREFIX}{chore['name']}.timer")
    print(f"{paint(chore['name'], 1)} is set up. `chores run {chore['name']}` tries it now, "
          f"`chores show {chore['name']}` shows how it went.")
    check_linger()
    return 0


# ---------------------------------------------------------------- the chores there are


def find(args, doing):
    """The chore named in `args`, or one picked; Cancelled when there is none to pick."""
    chores = load_chores()
    if args:
        word = args[0].lower()
        exact = [chore for chore in chores if chore["name"] == word]
        starting = [chore for chore in chores if chore["name"].startswith(word)]
        if exact or len(starting) == 1:
            return (exact or starting)[0]
        if starting:
            raise Trouble(f"Which one? {', '.join(chore['name'] for chore in starting)}")
        raise Trouble(f"There is no chore called {args[0]} (`chores list` shows them).")
    if not chores:
        raise Trouble("There are no chores yet: `chores add` sets one up.")
    if not sys.stdin.isatty():
        raise Trouble(f"Which chore? `chores {doing} <chore>`")
    return choose(f"{doing.capitalize()} which chore?",
                  [("", [(chore["name"], chore["when"], chore) for chore in chores])], filtering=True)


def print_output(lines, when, now):
    if lines is None:
        print(paint("Nothing it printed is kept: it has not run, or it was long ago.", 2))
        return
    if not lines:
        print(paint(f"Its run {shown_time(when, now)} printed nothing.", 2))
        return
    print(paint(f"What it printed {shown_time(when, now)}:", 2))
    if len(lines) > SHOWN_LINES:
        print(paint(f"  … {len(lines) - SHOWN_LINES} lines before these", 2))
    for line in lines[-SHOWN_LINES:]:
        print("  " + line)


def cmd_show(args):
    chore = find(args, "show")
    now = datetime.datetime.now()
    service, timer = f"{PREFIX}{chore['name']}.service", f"{PREFIX}{chore['name']}.timer"
    found = states([service, timer])
    print(paint(chore["name"], 1))
    note("does", what_it_does(chore))
    if chore["kind"] == "agent":
        note("runs", chore["run"])
    if chore["kind"] != "reminder":
        note("in", tidy(chore["folder"]))
    note("when", chore["when"])
    status = chore_status(chore, found, timers(), now).split(" · ")
    note("next", status[0])
    note("last", status[1])
    if chore["kind"] != "reminder" and (chore["tell"] != "never" or notifications()):
        note("tells", "you " + TELL[chore["tell"]] if chore["tell"] != "never" else "you nothing")
    note("files", tidy(unit_path(chore["name"], "{timer,service}")))
    print()
    print_output(*last_run(service, found.get(service, {})), now)
    return 0


def cmd_run(args):
    chore = find(args, "run")
    need_systemd()
    service = f"{PREFIX}{chore['name']}.service"
    print(paint(f"Running {chore['name']}… (Ctrl-C stops waiting; the chore carries on)", 2))
    try:
        subprocess.run(["systemctl", "--user", "start", service], capture_output=True,
                       stdin=subprocess.DEVNULL)
    except KeyboardInterrupt:
        print(f"\n{chore['name']} is still running. `chores show {chore['name']}` shows how it went.")
        return 0
    now = datetime.datetime.now()
    state = states([service]).get(service, {})
    print_output(*last_run(service, state), now)
    worked = state.get("Result") == "success"
    went = f"{chore['name']} {how_it_went(state, now).replace(' just now', '')}."
    print(paint(went, 1) if worked else paint(went, 1, 31))
    return 0 if worked else 1


def cmd_pause(args):
    chore = find(args, "pause")
    must("disable", "--now", f"{PREFIX}{chore['name']}.timer")
    print(f"{chore['name']} is paused. `chores resume {chore['name']}` starts it again.")
    return 0


def cmd_resume(args):
    chore = find(args, "resume")
    must("enable", "--now", f"{PREFIX}{chore['name']}.timer")
    print(f"{chore['name']} runs again: {chore['when']}.")
    return 0


def cmd_remove(args):
    chore = find(args, "remove")
    name = chore["name"]
    if sys.stdin.isatty() and not confirm(f"Remove {name} for good? ({what_it_does(chore)})", default=False):
        return 0
    systemctl("disable", "--now", f"{PREFIX}{name}.timer")
    for ending in ("timer", "service"):
        try:
            os.remove(unit_path(name, ending))
        except FileNotFoundError:
            pass
    try:
        os.remove(os.path.join(STAMPS, f"stamp-{PREFIX}{name}.timer"))
    except OSError:
        pass
    systemctl("daemon-reload")
    systemctl("reset-failed", f"{PREFIX}{name}.service")
    print(f"{name} is removed.")
    return 0


def cmd_change(args):
    if not sys.stdin.isatty():
        complain("Changing a chore asks questions: run `chores change` in a terminal.")
        return 2
    chore = find(args, "change")
    now = datetime.datetime.now()
    what = {"command": "What it runs", "agent": "What it asks", "reminder": "What it says"}[chore["kind"]]
    options = [("When it runs", chore["when"], "when"),
               (what, chore.get("job") or chore["run"], "what")]
    if chore["kind"] != "reminder":
        options.append(("Its folder", tidy(chore["folder"]), "folder"))
        if notifications():
            options.append(("Telling you", TELL[chore["tell"]], "tell"))
    picked = choose(f"Change what about {chore['name']}?", [("", options)])
    if picked == "when":
        chore["calendars"], chore["startup"], chore["when"], chore["once"] = ask_when(chore["kind"], now)
    elif picked == "folder":
        chore["folder"] = ask_folder("Run it in which folder?", chore["folder"])
    elif picked == "tell":
        chore["tell"] = ask_tell(chore["kind"], chore["tell"])
    elif chore["kind"] == "command":
        chore["run"] = ask_command(chore["run"])[0]
    elif chore["kind"] == "agent":
        chore["job"] = ask("What should it do?", prefill=chore.get("job"))
        chore["run"] = agent_line(chore["agent"] or "claude", chore["job"])
    else:
        chore["job"] = ask("Remind you of what?", prefill=chore.get("job"))
        chore["run"] = f"notify-send -a chores -u critical -- {shlex.quote(chore['job'])}"
    preview(chore, now)
    if not confirm(f"Change {chore['name']}?"):
        return 0
    write_units(chore)
    timer = f"{PREFIX}{chore['name']}.timer"
    if states([timer]).get(timer, {}).get("UnitFileState") != "disabled":
        must("restart", timer)  # so it counts from the new times
    print(f"{chore['name']} is changed.")
    return 0


def cmd_list(_):
    now = datetime.datetime.now()
    chores = load_chores()
    found = states([f"{PREFIX}{c['name']}.{ending}" for c in chores for ending in ("timer", "service")])
    listed = timers()
    width = max([len(chore["name"]) for chore in chores] + [10])
    if chores:
        print(paint("Your chores", 1))
        for chore in chores:
            print(f"  {chore['name']:<{width}}   {chore['when']} · "
                  + paint(chore_status(chore, found, listed, now), 2))
    else:
        print("No chores yet: `chores add` sets one up.")
    rest = others(now)
    if rest:
        print(paint("Also running by itself", 1))
        width = min(max(len(label) for label, _, _ in rest), 44)
        for label, about, _ in rest:
            label = label if len(label) <= width else label[:width - 1] + "…"
            print(f"  {label:<{width}}   " + paint(about, 2))
    return 0


def show_other(details, now):
    """What is known about a timer or crontab line chores did not make."""
    if details[0] == "cron":
        _, schedule, command = details
        note("cron", schedule, width=5)
        note("runs", command, width=5)
        print(paint("It is a line in your crontab: `crontab -e` changes it.", 2))
        return
    _, unit, service, fragment = details
    note("timer", unit, width=5)
    note("file", tidy(fragment or "?"), width=5)
    print()
    print_output(*last_run(service, states([service]).get(service, {})), now)


def menu():
    """Every chore on one screen, and what can be done with each."""
    while True:
        now = datetime.datetime.now()
        chores = load_chores()
        found = states([f"{PREFIX}{c['name']}.{ending}" for c in chores for ending in ("timer", "service")])
        listed = timers()
        sections = []
        if chores:
            sections.append(("Your chores", [
                (chore["name"], f"{chore['when']} · {chore_status(chore, found, listed, now)}", ("chore", chore))
                for chore in chores]))
        new = [(KINDS[key], f"chores add {key}", ("add", key)) for key in KINDS]
        if not notifications():
            new.pop()
        sections.append(("New chore", new))
        rest = others(now)
        if rest:
            sections.append(("Also running by itself", [(label, about, ("other", details))
                                                        for label, about, details in rest]))
        machines = copyto_machines()
        if machines:
            sections.append(("Your other machines", [(name, f"chores on {name}", ("on", name))
                                                     for name in machines]))
        count = f"{len(chores)} chore{'s' if len(chores) != 1 else ''}" if chores else "no chores yet"
        picked = choose(f"chores   {paint(count, 2)}", sections)
        try:
            if picked[0] == "add":
                cmd_add([picked[1]])
            elif picked[0] == "other":
                show_other(picked[1], now)
                print()
            elif picked[0] == "on":
                return cmd_on([picked[1]])
            else:
                chore_menu(picked[1], found, listed, now)
        except Cancelled:
            continue
        except Trouble as trouble:
            complain(str(trouble))


def chore_menu(chore, found, listed, now):
    name = chore["name"]
    paused = found.get(f"{PREFIX}{name}.timer", {}).get("UnitFileState") == "disabled"
    picked = choose(f"{name}   {paint(chore['when'] + ' · ' + chore_status(chore, found, listed, now), 2)}", [("", [
        ("Run it now", f"chores run {name}", cmd_run),
        ("Show it and its last run", f"chores show {name}", cmd_show),
        ("Change it", f"chores change {name}", cmd_change),
        ("Start it again", f"chores resume {name}", cmd_resume) if paused else
        ("Pause it", f"chores pause {name}", cmd_pause),
        ("Remove it", f"chores remove {name}", cmd_remove),
    ])])
    picked([name])
    print()


def cmd_help(_):
    print(__doc__.strip())
    return 0


COMMANDS = {
    "list": cmd_list,
    "add": cmd_add,
    "run": cmd_run,
    "show": cmd_show,
    "change": cmd_change,
    "pause": cmd_pause,
    "resume": cmd_resume,
    "remove": cmd_remove,
    "on": cmd_on,
    "help": cmd_help,
}


def main(argv):
    if argv and argv[0] in ("-h", "--help", "help"):
        return cmd_help([])
    if argv and argv[0] not in COMMANDS:
        complain(f"chores: no command called '{argv[0]}' (see `chores help`)")
        return 2
    if not argv and not sys.stdin.isatty():
        return cmd_help([])
    if readline:
        readline.parse_and_bind("tab: complete")
        readline.set_completer_delims(" \t\n")  # a path is one word, slashes and ~ included
    try:
        return COMMANDS[argv[0]](argv[1:]) if argv else menu()
    except Trouble as trouble:
        complain(str(trouble))
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
