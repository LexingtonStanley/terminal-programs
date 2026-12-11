#!/usr/bin/env python3
# terminal-programs: tune   (https://github.com/LexingtonStanley/terminal-programs)
"""tune - play music in cliamp from a menu: the providers you have set up and their
lists, the player, and setting up another provider.

    tune                 open the menu
    tune play [<provider>]
                         pick one of a provider's lists and play it
    tune open [<provider>]
                         open cliamp's window, on a provider if one is named
    tune now             say what is playing
    tune pause           pause, or play again
    tune next            next track             tune prev    the one before
    tune louder          3 dB louder            tune quieter 3 dB quieter
    tune stop            stop playing
    tune add [<provider>]
                         set up another provider (cliamp setup)
    tune settings        cliamp's own settings: its look, what it opens on, its tools
    tune quit            close cliamp playing in the background
    tune help            show this help

A list picked while cliamp is closed plays in the background, with no window; tune
then works as its remote control. Providers are the music sources cliamp knows:
Plex, Navidrome, Spotify, SoundCloud, radio and the rest.
"""

import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import time

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
INSTALL = "curl -fsSL https://cliamp.stream/install.sh | sh"
STEP = 3  # dB, for louder and quieter

# cliamp's providers, in its own order: key, name, what it is (for setting one up).
PROVIDERS = [
    ("cliamp", "cliamp radio", "cliamp's own channels: lofi, synthwave and more"),
    ("radio", "Radio", "internet radio stations"),
    ("local", "Your playlists", "cliamp's own playlists and favourites"),
    ("podcast", "Podcasts", "podcasts, by search"),
    ("navidrome", "Navidrome", "your Navidrome or Subsonic server"),
    ("telegram", "Telegram", "music shared in your Telegram chats"),
    ("lyrion", "Lyrion", "your Lyrion Music Server"),
    ("plex", "Plex", "your Plex server"),
    ("jellyfin", "Jellyfin", "your Jellyfin server"),
    ("emby", "Emby", "your Emby server"),
    ("spotify", "Spotify", "a Spotify Premium account"),
    ("qobuz", "Qobuz", "a Qobuz account"),
    ("tidal", "Tidal", "a Tidal account"),
    ("ibroadcast", "iBroadcast", "an iBroadcast account"),
    ("bandcamp", "Bandcamp", "your Bandcamp collection"),
    ("soundcloud", "SoundCloud", "SoundCloud, with or without an account"),
    ("mixcloud", "Mixcloud", "DJ mixes and radio shows"),
    ("netease", "NetEase", "NetEase Cloud Music"),
    ("yandex", "Yandex Music", "a Yandex Music account"),
    ("audiobookshelf", "Audiobookshelf", "your Audiobookshelf server"),
    ("yt", "YouTube (All)", "YouTube and YouTube Music together"),
    ("youtube", "YouTube", "YouTube, signed in through your browser"),
    ("ytmusic", "YouTube Music", "YouTube Music, signed in through your browser"),
]
NAMES = {key: name for key, name, _ in PROVIDERS}
ABOUT = {key: about for key, _, about in PROVIDERS}
ALWAYS = ["cliamp", "radio", "local", "podcast"]  # need no setting up
# What `cliamp setup <provider>` can set up.
SETUP = ["navidrome", "lyrion", "plex", "jellyfin", "emby", "audiobookshelf", "spotify",
         "qobuz", "tidal", "ytmusic", "bandcamp", "yandex", "soundcloud", "mixcloud",
         "netease", "telegram"]


class Cancelled(Exception):
    """The user backed out of a question."""


class Trouble(Exception):
    """cliamp could not do what was asked; the message says why."""


# ---------------------------------------------------------------- talking to the user


def paint(text, *codes):
    return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m" if COLOUR else text


def complain(text):
    print(paint(text, 31), file=sys.stderr)


def note(heading, *answers):
    print(f"{paint(heading + ':', 2)} " + ("\n" + " " * (len(heading) + 2)).join(answers))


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
    width = min(48, max(len(label) for _, options in sections for label, _, _ in options))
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
            for n in range(first, min(first + visible, len(rows))):
                text, value = rows[n]
                if value is not None:
                    label, note_text, _ = text
                    label = label if len(label) <= width else label[:width - 1] + "…"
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


# ---------------------------------------------------------------- cliamp


def config_dir():
    """Where cliamp keeps its settings, found the way cliamp finds it."""
    if os.environ.get("CLIAMP_CONFIG_DIR"):
        return os.environ["CLIAMP_CONFIG_DIR"]
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "cliamp")


def read_config():
    """cliamp's config.toml as {section: {key: value}}; {} when there is none. Only
    which settings are there is looked at: their values are never shown."""
    try:
        with open(os.path.join(config_dir(), "config.toml"), "rb") as file:
            raw = file.read()
    except OSError:
        return {}
    try:
        import tomllib  # Python 3.11 and newer
        return tomllib.loads(raw.decode("utf-8", "replace"))
    except ImportError:
        pass
    except ValueError:
        return {}
    data, section = {}, {}
    for line in raw.decode("utf-8", "replace").splitlines():  # enough for the rules below
        line = line.strip()
        if line.startswith("[") and line.endswith("]") and not line.startswith("[["):
            section = data.setdefault(line[1:-1].strip(), {})
        elif "=" in line and not line.startswith("#"):
            key, value = (part.strip() for part in line.split("=", 1))
            value = value.split(" #")[0].strip()
            section[key] = {"true": True, "false": False}.get(value, value.strip("\"'"))
    return data


def configured_in(config):
    """The providers config.toml turns on, by cliamp's rules (docs/configuration.md)."""
    def has(section, *keys):
        values = config.get(section)
        return isinstance(values, dict) and all(values.get(key) for key in keys)

    def section_on(section):
        return isinstance(config.get(section), dict) and config[section].get("enabled") is not False

    def opted_in(section):
        return isinstance(config.get(section), dict) and config[section].get("enabled") is True

    on = {
        "navidrome": has("navidrome", "url") or bool(os.environ.get("NAVIDROME_URL")),
        "telegram": has("telegram", "api_id", "api_hash"),
        "lyrion": has("lyrion", "url"),
        "plex": has("plex", "token"),
        "jellyfin": has("jellyfin", "url"),
        "emby": has("emby", "url"),
        "spotify": section_on("spotify"),
        "qobuz": section_on("qobuz"),
        "tidal": section_on("tidal"),
        "ibroadcast": has("ibroadcast", "client_id"),
        "bandcamp": has("bandcamp", "user", "password"),
        "soundcloud": opted_in("soundcloud"),
        "mixcloud": opted_in("mixcloud"),
        "netease": opted_in("netease"),
        "yandex": opted_in("yandex") and has("yandex", "token"),
        "audiobookshelf": has("audiobookshelf", "url"),
    }
    youtube = section_on("ytmusic") and shutil.which("yt-dlp") is not None
    return ALWAYS + [key for key, _, _ in PROVIDERS if on.get(key)] + (
        ["yt", "youtube", "ytmusic"] if youtube else [])


def cliamp(*args):
    """Run cliamp and return (status, what it printed)."""
    done = subprocess.run(["cliamp", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def status():
    """What the running cliamp is doing, or None when it is not running."""
    code, output = cliamp("status", "--json")
    try:
        found = json.loads(output) if code == 0 else None
    except ValueError:
        return None
    return found if isinstance(found, dict) and found.get("ok") else None


def remote(operation, **parameters):
    """Ask the running cliamp to do `operation`, and return its answer."""
    code, output = cliamp("remote", "call", operation, "--params", json.dumps(parameters), "--wait")
    try:
        answer = json.loads(output)
    except ValueError:
        raise Trouble(output or f"cliamp could not {operation}") from None
    job = answer.get("job") or {}
    result = job.get("result") or {}
    if code or not answer.get("ok") or job.get("state") != "succeeded" or result.get("ok") is False:
        error = job.get("error") or answer.get("error") or result.get("error") or "it failed"
        raise Trouble(f"cliamp could not {operation}: {error}")
    return result


def providers(running):
    """The providers set up, as keys, in cliamp's order."""
    if running:
        try:
            return [p["key"] for p in remote("provider.list")["providers"]]
        except (Trouble, KeyError, TypeError):
            pass
    return configured_in(read_config())


def lists_of(provider):
    """A provider's lists, as (id, name, section, tracks), asking for them page by page."""
    found, offset = [], 0
    while True:
        page = remote("provider.playlists", provider=provider, offset=offset, limit=500)
        lists = page.get("playlists") or []
        found += [(p["id"], p.get("name") or p["id"], p.get("section") or "", p.get("track_count"))
                  for p in lists]
        offset += len(lists)
        if not lists or offset >= (page.get("total") or 0):
            return found


def playing_line(state):
    """What is playing, in a few words."""
    if state is None:
        return "cliamp is not running"
    track = state.get("track") or {}
    what = " – ".join(part for part in (track.get("artist"), track.get("title")) if part)
    if track.get("album") and track.get("album") != "-":
        what += f" ({track['album']})"
    doing = {"playing": "Playing", "paused": "Paused", "stopped": "Stopped"}.get(
        state.get("state"), str(state.get("state", "")).capitalize())
    return f"{doing}: {what}" if what and doing != "Stopped" else doing


def background_pid():
    """The process id of cliamp when it runs in the background with no window, else None."""
    try:
        with open(os.path.join(config_dir(), "cliamp.sock.pid"), encoding="utf-8") as file:
            pid = int(file.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as file:
            words = file.read().split(b"\0")
    except (OSError, ValueError):
        return None
    return pid if b"--daemon" in words or b"-d" in words else None


def start_background():
    """Start cliamp with no window, for tune to drive, and wait until it answers."""
    note("cliamp", "starting in the background")
    subprocess.Popen(["cliamp", "--daemon"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if status() is not None:
            return
        time.sleep(0.2)
    raise Trouble("cliamp did not start; try `cliamp` on its own to see why.")


def need_cliamp():
    """Make sure cliamp is installed, offering to install it."""
    if shutil.which("cliamp"):
        return
    complain("cliamp is not installed.")
    if not sys.stdin.isatty():
        sys.exit(f"Install it with: {INSTALL}")
    print(paint(INSTALL, 32))
    if not confirm("Install cliamp now?"):
        raise Cancelled
    if subprocess.run(["sh", "-c", INSTALL]).returncode or not shutil.which("cliamp"):
        sys.exit("cliamp did not install; see above.")


def become_cliamp(*args):
    """Hand the terminal over to cliamp's own window."""
    print(paint(" ".join(["cliamp", *args]), 32))
    sys.stdout.flush()
    os.execvp("cliamp", ["cliamp", *args])


# ---------------------------------------------------------------- commands


def pick_provider(heading, keys):
    options = [(NAMES.get(key, key), f"tune play {key}", key) for key in keys]
    return choose(heading, [("", options)], filtering=len(options) > 8)


def cmd_play(args, state=None):
    state = state if state is not None else status()
    known = providers(state is not None)
    key = args[0] if args else pick_provider("Play from", known)
    if key not in known:
        complain(f"{NAMES.get(key, key)} is not set up in cliamp yet."
                 if key in NAMES else f"cliamp has no provider called '{key}'.")
        if key in SETUP and sys.stdin.isatty() and confirm(f"Set up {NAMES[key]} now?"):
            return cmd_add([key])
        return 1
    name = NAMES.get(key, key)
    if state is None:
        if not sys.stdin.isatty():
            sys.exit("cliamp is not running. Open it with `tune open`.")
        how = choose(f"cliamp is not running. Play from {name}:", [("", [
            ("Pick a list here", "it plays in the background, with no window", "here"),
            (f"Open cliamp on {name}", f"tune open {key}", "open"),
        ])])
        if how == "open":
            return cmd_open([key])
        start_background()
    lists = lists_of(key)
    if not lists:
        print(f"{name} has no lists to pick from here; search it in cliamp's own window "
              f"(`tune open {key}` when cliamp is not already open).")
        return 1
    sections = {}
    for list_id, list_name, section, tracks in lists:
        sections.setdefault(section, []).append(
            (list_name, f"{tracks} tracks" if tracks else "", list_id))
    picked = choose(f"{name}: which list?", list(sections.items()), filtering=True)
    remote("provider.load", provider=key, playlist=picked)
    note("Playing", next(n for i, n, _, _ in lists if i == picked) + f"   ({name})")
    return 0


def cmd_open(args):
    state = status()
    if state is not None:
        if background_pid() is None:
            complain("cliamp is open in another window already; switch to it there.")
            return 1
        if not (sys.stdin.isatty() and confirm("cliamp is playing in the background. "
                                               "Close it and open its window instead?")):
            return 1
        cmd_quit([], ask=False)
    if args:
        if args[0] not in NAMES or args[0] == "local":
            complain(f"cliamp cannot open on '{args[0]}'; try one of: "
                     + ", ".join(k for k in providers(False) if k != "local"))
            return 1
        become_cliamp("--provider", args[0])
    become_cliamp()


def control(word, done):
    """Pass a player key to the running cliamp: pause, next and the rest."""
    def command(_):
        if status() is None:
            complain("cliamp is not running. Start some music with `tune play`.")
            return 1
        code, output = cliamp(word)
        if code:
            complain(output or f"cliamp could not {word}.")
            return 1
        note("Player", done)
        return 0
    return command


def volume(change):
    def command(_):
        if status() is None:
            complain("cliamp is not running. Start some music with `tune play`.")
            return 1
        level = remote("volume.adjust", value=change).get("volume")
        note("Volume", f"{level:+g} dB" if isinstance(level, (int, float)) else "changed")
        return 0
    return command


def cmd_now(_):
    state = status()
    print(playing_line(state))
    return 0 if state is not None else 1


def cmd_add(args):
    """Set a provider up, in cliamp's own setup screens."""
    if args:
        key = args[0]
        if key not in SETUP:
            complain(f"cliamp cannot set up '{key}' here; it can set up: " + ", ".join(SETUP))
            return 1
    else:
        done = set(providers(status() is not None))
        new = [(NAMES[k], ABOUT[k], k) for k in SETUP if k not in done]
        again = [(NAMES[k], "set up already: change it", k) for k in SETUP if k in done]
        key = choose("Set up which provider?", [("New", new), ("Set up already", again)],
                     filtering=True)
    if status() is not None:
        print(paint("(cliamp picks it up the next time it starts)", 2))
    become_cliamp("setup", key)


def cmd_settings(_):
    become_cliamp("setup")


def cmd_quit(_, ask=True):
    pid = background_pid()
    if status() is None:
        print("cliamp is not running.")
        return 0
    if pid is None:
        complain("cliamp is open in a window; close it there (press q in it).")
        return 1
    if ask and sys.stdin.isatty() and not confirm("Close cliamp? The music stops."):
        return 0
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while status() is not None and time.monotonic() < deadline:
        time.sleep(0.2)
    note("cliamp", "closed")
    return 0


def cmd_help(_):
    print(__doc__.strip())
    return 0


COMMANDS = {
    "play": cmd_play,
    "open": cmd_open,
    "now": cmd_now,
    "pause": control("toggle", "paused, or playing again"),
    "next": control("next", "next track"),
    "prev": control("prev", "the track before"),
    "stop": control("stop", "stopped"),
    "louder": volume(STEP),
    "quieter": volume(-STEP),
    "add": cmd_add,
    "settings": cmd_settings,
    "quit": cmd_quit,
    "help": cmd_help,
}


def menu():
    """The whole of tune on one screen, kept open while it works as a remote control."""
    while True:
        state = status()
        known = providers(state is not None)
        play = [(NAMES.get(k, k), f"tune play {k}", ("play", k)) for k in known]
        sections = [("Play from", play)]
        if state is not None:
            sections.append(("Player", [
                ("Pause or play", "tune pause", ("pause",)),
                ("Next track", "tune next", ("next",)),
                ("Track before", "tune prev", ("prev",)),
                ("Louder", "tune louder", ("louder",)),
                ("Quieter", "tune quieter", ("quieter",)),
                ("Stop", "tune stop", ("stop",)),
            ]))
        more = [] if state is not None else [("Open cliamp", "tune open", ("open",))]
        more += [("Set up another provider", "tune add", ("add",)),
                 ("Settings", "tune settings", ("settings",))]
        if state is not None and background_pid() is not None:
            more.append(("Close cliamp", "tune quit", ("quit",)))
        sections.append(("cliamp", more))
        picked = choose(f"tune   {paint(playing_line(state), 2)}", sections)
        try:
            if picked[0] == "play":
                cmd_play([picked[1]], state)
            else:
                COMMANDS[picked[0]]([])
        except Cancelled:
            continue
        except Trouble as trouble:
            complain(str(trouble))


def main(argv):
    if argv and argv[0] in ("-h", "--help", "help"):
        return cmd_help([])
    if argv and argv[0] not in COMMANDS:
        complain(f"tune: no command called '{argv[0]}' (see `tune help`)")
        return 2
    if not argv and not sys.stdin.isatty():
        return cmd_help([])
    need_cliamp()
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
