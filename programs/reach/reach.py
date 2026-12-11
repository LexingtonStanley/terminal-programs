#!/usr/bin/env python3
# terminal-programs: reach   (https://github.com/LexingtonStanley/terminal-programs)
"""reach - see whether you can get to a machine and, when you cannot, where the trouble is.

    reach                       choose what to do
    reach check [<machine> [<port>]]
                                check a machine, picking it when none is given
    reach <machine> [<port>]    check a machine by name or address: is its name found,
                                does it answer a ping, is the port open
    reach me [<machine> [<port>]]
                                is the trouble with this computer itself? Checks its
                                address, the router, names, and getting out to the wider
                                network (to example.com, port 443, unless told another)
    reach wait <machine> [<port>]
                                check every few seconds until it answers, or the port
                                is open
    reach help                  show this help

A check looks the name up with getent, sends three pings, and tries the one port given:
nothing more. When nothing answers, reach also pings the router, to say whether this
computer's own connection is working.

The machines checked lately are kept in ~/.local/share/reach/recent.json. Those saved in
copyto are offered too.
"""

import ipaddress
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import termios
import time

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
DATA = os.path.join(
    os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "reach"
)
RECENT = os.path.join(DATA, "recent.json")
COPYTO = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "copyto",
    "machines.json",
)
KEPT = 8  # machines checked lately that are remembered

PACKETS = 3  # pings sent to a machine at a time; one at a time while waiting for it
PORT_TIMEOUT = 2  # seconds for a port to answer (one, while waiting)
LOOKUP_TIMEOUT = 5  # seconds for a name server to answer
PAUSE, LONGEST = 2, 600  # seconds between checks while waiting, and how long to wait
OUTSIDE = ("example.com", 443)  # a machine on the wider network, for checking this computer
# Addresses that exist only in documentation. reach asks the system which way it would send
# to them, to learn this computer's own address and the router it goes through. Nothing is
# ever sent to them.
ANYWHERE = ("192.0.2.1", "2001:db8::1")
SAID = set()  # programs already reported missing, so each is reported once
PACKAGES = {"ping": "iputils-ping", "getent": "libc-bin", "ip": "iproute2"}
LOST = {
    "ping": "machines cannot be pinged.",
    "getent": "names cannot be looked up; use an address instead.",
    "ip": "this computer's own address and router cannot be found.",
}
PORT_WORDS = {  # what a port did, and the colour it is shown in
    "open": ("open, {ms}", 32),
    "closed": ("closed: nothing is listening on it", 33),
    "silent": ("no answer", 31),
}
PORTS = [  # offered when a port is asked for: (port, label, note)
    (None, "None", "just see whether it answers a ping"),
    (22, "22", "ssh: logging in and copying files to it"),
    (443, "443", "https: secure web pages"),
    (80, "80", "http: web pages"),
    (8080, "8080", "a web app being developed"),
]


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


def say(text, *codes):
    print(paint(text, *codes) if codes else text)


def hint(text):
    """What to do next, under a verdict."""
    say("  " + text, 2)


def step(label, text, *codes):
    """One step of a check and what it found, such as 'Ping   3 of 3 answered, 2.0 ms'."""
    say(f"  {label:<9} {paint(text, *codes) if codes else text}")


def how_long(ms):
    """A time in milliseconds, such as 'under 0.1 ms', '0.4 ms' or '150 ms'."""
    if ms < 0.05:
        return "under 0.1 ms"
    return f"{ms:.1f} ms" if ms < 10 else f"{ms:.0f} ms"


# ---------------------------------------------------------------- the system programs
#
# reach drives three programs that come with Ubuntu and Debian: getent looks a name up,
# ping sends pings, and ip says which way this computer would send to an address.


def where_is(name):
    """Where the system program `name` is, or None when it is not installed, in which case
    it says how to get it. Some live in /usr/sbin, which is not on everyone's PATH."""
    found = shutil.which(name) or next(
        (path for path in (f"/usr/sbin/{name}", f"/sbin/{name}") if os.access(path, os.X_OK)),
        None,
    )
    if found is None and name not in SAID:
        SAID.add(name)  # said once, though it may be missed several times
        complain(f"reach: {name} is not installed, so {LOST[name]}"
                 f" On Ubuntu: sudo apt install {PACKAGES[name]}.")
    return found


def run(name, *arguments, timeout=None):
    """Run one of the system programs reach uses, without showing what it prints, and
    return what it did, with what it printed in `stdout` and `stderr`. None when the
    program is missing (having said how to get it). Raises subprocess.TimeoutExpired when
    it takes longer than `timeout` seconds."""
    program = where_is(name)
    if program is None:
        return None
    done = subprocess.run(
        [program, *arguments], capture_output=True, text=True, timeout=timeout,
        env=dict(os.environ, LC_ALL="C"),  # in English, whatever language is set
    )
    return done


def lookup(host):
    """Look `host` up: its addresses, and what became of that: "found"; "none", no name
    server knows it; "slow", none answered in time; or "missing", names cannot be looked
    up on this computer."""
    try:
        text = run("getent", "ahosts", host, timeout=LOOKUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return [], "slow"
    if text is None:
        return [], "missing"
    # One line per address and way of using it; the address comes first on each.
    lines = [line for line in text.stdout.splitlines() if line]
    addresses = list(dict.fromkeys(line.split()[0] for line in lines))
    return addresses, "found" if addresses else "none"


def ping(address, packets=PACKETS):
    """Send `packets` pings to `address`. Returns how many answered and their average
    time in ms (None when none did), and, when ping itself could not send them, what it
    said about that, such as "socket: Operation not permitted". None when ping is missing.
    That third item matters: a machine that got no pings has not failed to answer them."""
    try:
        done = run("ping", "-c", str(packets), "-i", "0.4", "-W", "1", address)
    except subprocess.TimeoutExpired:
        return 0, None, "it did not finish"
    if done is None:
        return None
    times = [float(ms) for ms in re.findall(r"icmp_seq=\d+ ttl=\d+ time=([\d.]+)", done.stdout)]
    if not times and done.stderr.strip():  # nothing came back, and ping said why
        said = [line.split(": ", 1)[-1].strip() for line in done.stderr.strip().splitlines()]
        return 0, None, "; ".join(said)
    return len(times), sum(times) / len(times) if times else None, None


def try_port(address, port, timeout=PORT_TIMEOUT):
    """Try to connect to `port` on `address`. Returns what became of it, and how long that
    took in ms: "open"; "closed", it answered that nothing is listening there; "silent",
    no answer came; or, when it could not be tried, why, such as "Network is unreachable"."""
    started = time.monotonic()
    try:
        socket.create_connection((address, port), timeout=timeout).close()
        state = "open"
    except ConnectionRefusedError:
        state = "closed"
    except socket.timeout:
        state = "silent"
    except OSError as error:
        state = error.strerror or str(error)
    return state, (time.monotonic() - started) * 1000


def route(address):
    """Which way this computer would send to `address`: the gateway on the way (None when
    `address` is on the same network), the connection used, such as wlan0, and the address
    this computer sends from. Each is None when it could not be found out."""
    done = run("ip", "route", "get", address)
    found = dict(re.findall(r"\b(via|dev|src) (\S+)", done.stdout if done else ""))
    return found.get("via"), found.get("dev"), found.get("src")


def way_out():
    """How this computer leaves its own network, as route() tells it: (gateway, connection,
    address). None for ip is missing, or (None, None, None) when there is no way out."""
    if where_is("ip") is None:
        return None
    for probe in ANYWHERE:
        gateway, connection, address = route(probe)
        if gateway or address:
            return gateway, connection, address
    return None, None, None


def own_connection(address=None):
    """Whether this computer's own connection works, for when nothing answered: the
    router on the way to `address` (or the one out of this network), and what pinging it
    returned (None when there is none to ask about, or ping is missing)."""
    out = way_out()
    if out is None:
        return None, None
    gateway = (route(address)[0] if address else None) or out[0]
    replied = ping(gateway) if gateway else None
    if replied and replied[2] is not None:  # ping could not send: nothing to conclude
        replied = None
    return gateway, replied


def is_address(text):
    try:
        ipaddress.ip_address(text.split("%")[0])  # an address may end in %wlan0
        return True
    except ValueError:
        return False


def one_of_each(addresses):
    """The first IPv4 address and the first IPv6 one, in the order given: one to try, and
    the other to fall back on when the first does not answer at all."""
    kinds, chosen = set(), []
    for address in addresses:
        if not is_address(address):
            continue
        kind = ipaddress.ip_address(address.split("%")[0]).version
        if kind not in kinds:
            kinds.add(kind)
            chosen.append(address)
    return chosen


# ---------------------------------------------------------------- checking a machine


def alive(attempt):
    """Whether an address showed any sign that the machine is on: it answered a ping, or
    said something about the port, open or closed."""
    answered = (attempt["ping"] or (0, None, None))[0]
    return answered > 0 or attempt["port"] in ("open", "closed")


def check(host, port, quick=False, show=True):
    """Find out whether `host` can be got to, and its `port` if one is given. Returns what
    was found:

        name    what became of looking the name up: "address", there was nothing to look
                up; "found"; "none", no name server knows it; "slow", none answered in
                time; or "missing", names cannot be looked up on this computer
        tried   one record for each address tried, in order. Its "ping" is how many were
                answered and their average time, or None when ping is missing; with a
                third item, ping itself could not send, and it is what ping said. Its
                "port" is what became of the port, or None. One address of each kind is
                tried, stopping at the first that showed any sign of life.

    With `show`, each step is printed as it happens. With `quick`, one ping is sent and a
    port gets one second, which keeps each check short while waiting for a machine."""
    found = {"host": host, "port": port, "name": "address", "tried": []}
    addresses = [host]
    if not is_address(host):
        addresses, found["name"] = lookup(host)
    if show:
        say(host + (f", port {port}" if port else ""), 1)
        if found["name"] == "found":
            more = f"   (and {len(addresses) - 1} more)" if len(addresses) > 1 else ""
            step("Name", addresses[0] + more)
        elif found["name"] == "none":
            step("Name", "not found", 31)
        elif found["name"] == "slow":
            step("Name", "the name server did not answer", 31)
    sent = 1 if quick else PACKETS
    trying = one_of_each(addresses)
    for n, address in enumerate(trying):
        attempt = {"address": address, "ping": ping(address, sent), "port": None}
        if port:
            attempt["port"], attempt["ms"] = try_port(address, port, 1 if quick else PORT_TIMEOUT)
        found["tried"].append(attempt)
        if show:
            at = f"{address}: " if n else ""  # a second address says which it is
            if attempt["ping"] is not None:
                answered, ms, could_not = attempt["ping"]
                if could_not:
                    step("Ping", f"{at}could not be sent: {could_not}", 31)
                elif answered:
                    step("Ping", f"{at}{answered} of {sent} answered, {how_long(ms)}", 32)
                else:
                    step("Ping", f"{at}no answer", 31)
            if port:
                text, code = PORT_WORDS.get(attempt["port"], (attempt["port"], 31))
                text = text.replace("{ms}", how_long(attempt["ms"]))
                step(f"Port {port}", at + text, code)
        if alive(attempt):
            break
    return found


def conclude(found):
    """Say whether the machine can be got to and, when it is not, where the trouble is.
    Returns the exit status: 0 when it answers and its port, if any, is open; else 1."""
    host, port = found["host"], found["port"]
    last = found["tried"][-1] if found["tried"] else None
    pings = (last["ping"] or (0,))[0] if last else 0  # pings that were answered
    sent = last is not None and last["ping"] is not None and last["ping"][2] is None
    up = last is not None and alive(last)
    if up and (port is None or last["port"] == "open"):
        if port is None:
            say(f"Up: {host} answers.", 32)
        elif pings:
            say(f"Up, and port {port} is open.", 32)
        elif sent:  # pings were sent, and none was answered: the port shows it is on
            say(f"Up: {host} does not answer a ping, but port {port} is open.", 32)
        else:  # ping is missing, or could not send
            say(f"Up: port {port} is open.", 32)
        return 0
    if up:  # the machine is on, but the port asked about is not open
        if last["port"] == "closed":
            say(f"{host} is up, but nothing is listening on port {port}.", 33)
            hint("The machine is on. Start the program that should answer on the port,"
                 " or check the port number.")
        else:
            say(f"{host} is up, but port {port} gives no answer.", 33)
            hint("A firewall on the machine, or on the way to it, may be blocking the port.")
        return 1

    # Nothing showed the machine to be on.
    address = last["address"] if last else None
    if last is None:  # there was no address to try
        if found["name"] == "none":
            say(f"Not reachable: no address was found for {host}.", 31)
            hint("Check the name is right, or use the machine's address instead.")
        elif found["name"] == "slow":
            say("Not reachable: the name server did not answer, so there is no address"
                 " to try.", 31)
            hint("Names are not being looked up. Run `reach me` to check this computer's"
                 " connection.")
        else:
            say(f"Not reachable: {host} could not be looked up.", 31)
            hint("Use the machine's address instead, as `reach 192.168.1.5`.")
    elif last["port"] not in (None, "open", "closed", "silent"):
        # The port could not be tried at all: the system said why.
        say(f"{host} could not be reached: {last['port']}.", 31)
        hint("This computer has no way to that address, as things stand. Run `reach me` to"
             " check its connection.")
    elif not sent and port is None:  # ping is missing, or could not send: said above
        say(f"Could not tell whether {host} is up.", 31)
        if last["ping"] is None:
            hint("Nothing can be pinged on this computer until ping is installed."
                 f" Meanwhile, try a port: `reach {host} 22`.")
        else:
            hint("ping cannot send from this computer, so nothing can be learnt from it"
                 f" here. Try a port instead: `reach {host} 22`.")
            if "not permitted" in last["ping"][2]:
                hint("On Ubuntu, `sudo apt install --reinstall iputils-ping` usually gives"
                     " ping back the right to send.")
    elif not sent:
        say(f"{host} does not answer on port {port}.", 31)
        hint("It may be off or asleep, or a firewall may be in the way. Nothing can be"
             " pinged from this computer, so a port is all that can be tried.")
    elif pings == 0 and port is None:
        say(f"{host} does not answer a ping.", 31)
        hint(f"It may be off or asleep, or it may not answer pings. Try one of its ports:"
             f" `reach {host} 22`.")
    else:  # no ping was answered, and the port gave no answer either
        say(f"{host} does not answer: not to a ping, nor on port {port}.", 31)
        hint("It may be off or asleep, or a firewall may be dropping everything."
             " Ask whoever looks after the machine.")

    router, replied = own_connection(address)
    if replied is not None:  # otherwise there was no router to ask, or ping is missing
        if replied[0]:
            hint(f"The router at {router} answers, so this computer's own connection is"
                 " fine.")
        else:
            hint(f"The router at {router} does not answer a ping either, so the trouble"
                 " may be with this computer's own connection. Try `reach me`.")
    return 1


# ---------------------------------------------------------------- checking this computer


def cmd_me(args):
    """Check this computer's own connection: its address, the router, names, and getting
    out to the wider network."""
    if len(args) > 2:
        sys.exit("usage: reach me [<machine> [<port>]]")
    outside = args[0] if args else OUTSIDE[0]
    port = port_number(args[1], "443") if len(args) == 2 else OUTSIDE[1]
    say("This computer", 1)

    router, silent_router = None, False
    out = way_out()
    if out is not None:
        router, connection, address = out
        if router is None and address is None:
            step("Address", "none: this computer is not connected to a network", 31)
            say("Not connected.", 31)
            hint("Check that Wi-Fi is turned on or the cable is plugged in, then run"
                 " `reach me` again.")
            return 1
        step("Address", f"{address} on {connection}" if address else "not found")
        if router is None:
            step("Router", "none: this network has no way to other networks", 33)
        else:
            replied = ping(router)
            if replied is None:
                pass  # ping is missing: that has been said, with how to get it
            elif replied[2] is not None:
                step("Router", f"could not be pinged: {replied[2]}", 31)
            elif replied[0]:
                step("Router", f"{router} answers, {how_long(replied[1])}", 32)
            else:
                silent_router = True
                step("Router", f"{router} does not answer a ping", 31)

    addresses, name = [outside], "address"
    if not is_address(outside):
        addresses, name = lookup(outside)
        if name == "found":
            step("Names", f"{outside} is found", 32)
        elif name == "none":
            step("Names", "not found", 31)
        elif name == "slow":
            step("Names", "the name server did not answer", 31)

    state, ms = None, None
    if name in ("found", "address"):
        for address in one_of_each(addresses):
            state, ms = try_port(address, port)
            if state != "silent":  # an answer of any kind is the machine's own
                break
        if state == "open":
            step("Outside", f"{outside} answers on port {port}, {how_long(ms)}", 32)
        elif state == "closed":
            step("Outside", f"{outside} refuses the connection on port {port}", 33)
        else:
            step("Outside", f"{outside} does not answer on port {port}", 31)

    if state == "open":
        say("Your connection works.", 32)
        if silent_router:
            hint(f"The router at {router} does not answer a ping, which is no trouble in"
                 " itself: some routers are set not to.")
        return 0
    if out is not None and router is None:
        say("This network has no way to other networks, so they cannot be reached from"
            " here.", 31)
        hint("Check this connection's settings, or join another network.")
        return 1

    if name == "none":
        say(f"No address was found for {outside}, so names are not being looked up.", 31)
        hint("The network's name server may be unreachable. Restart the router, then run"
             " `reach me` again.")
    elif name == "slow":
        say("The name server did not answer.", 31)
        hint("The internet connection may be down. Restart the router, then run"
             " `reach me` again.")
    elif name == "missing":
        say(f"{outside} could not be looked up.", 31)
        hint(f"Until getent is installed, give an address instead: `reach me 1.1.1.1 {port}`.")
    elif state == "closed":
        say(f"{outside} was found, but refused the connection on port {port}.", 33)
        hint("Something else may be answering in its place: the network may want you to"
             " sign in first. Open a web page to check.")
    elif silent_router:
        say(f"{outside} was found, but does not answer on port {port}, and the router"
            " does not answer either.", 31)
        hint("Check the router: whether it is on, and whether its lights are as they"
             " usually are.")
    else:
        say(f"{outside} was found, but does not answer on port {port}.", 31)
        hint("The internet connection may be down, or the network may block that site."
             " Restart the router, then run `reach me` again.")
    return 1


# ---------------------------------------------------------------- waiting for a machine


def waiting_for(found):
    """Whether a check found what `reach wait` waits for: the machine answering, or its
    port being open."""
    last = found["tried"][-1] if found["tried"] else None
    return last is not None and alive(last) and (found["port"] is None or last["port"] == "open")


def cmd_wait(args):
    """Check a machine every few seconds until it answers, or its port is open."""
    host, port = machine(args, "usage: reach wait <machine> [<port>]")
    target = host + (f", port {port}" if port else "")
    say(f"Waiting for {target}. Ctrl-C stops.")
    started, shown, waiting = time.monotonic(), False, "not answering yet"
    try:
        while True:
            found = check(host, port, quick=True, show=False)
            if waiting_for(found):
                break
            seconds = int(time.monotonic() - started)
            if seconds > LONGEST:
                if shown:
                    print()
                complain(f"Gave up after {LONGEST // 60} minutes: {target} still does not"
                         " answer.")
                return 1
            if found["tried"] and alive(found["tried"][-1]):
                waiting = f"answering, but port {port} is not open yet"
            else:
                waiting = "not answering yet"
            print(f"\r  {seconds} s: {waiting}".ljust(60), end="", flush=True)
            shown = True
            time.sleep(PAUSE)
    except KeyboardInterrupt:
        if shown:
            print()
        complain(f"Stopped waiting after {int(time.monotonic() - started)} seconds:"
                 f" {target} {waiting}.")
        raise
    if shown:
        print()
    seconds = int(time.monotonic() - started)
    up = f"{host} answers on port {port}" if port else f"{host} is up"
    say(up + (f" after {seconds} seconds." if seconds else " already."), 32)
    remember(host, port)
    return 0


# ---------------------------------------------------------------- which machine, and which port


def recent():
    """The machines checked lately, most recent first, as [(name or address, port)]."""
    try:
        with open(RECENT, encoding="utf-8") as file:
            saved = json.load(file)
        return [(host, port) for host, port in saved if isinstance(host, str)]
    except (OSError, ValueError, TypeError):
        return []  # none yet, or a file that cannot be read: it starts again


def remember(host, port):
    """Put a machine first among those checked lately, of which eight are kept."""
    kept = [[host, port]] + [[other, its_port] for other, its_port in recent() if other != host]
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(RECENT + ".tmp", "w", encoding="utf-8") as file:
            json.dump(kept[:KEPT], file)
        os.replace(RECENT + ".tmp", RECENT)
    except OSError:
        pass  # only a convenience: being able to check matters more than remembering


def copyto_machines():
    """The machines saved in copyto, as [(host, port)]: its port is the ssh port, the one
    worth trying. Nothing where copyto has no list, or it cannot be read."""
    try:
        with open(COPYTO, encoding="utf-8") as file:
            saved = json.load(file)["machines"]
        try:
            with open(os.path.join(os.path.dirname(COPYTO), "this"), encoding="utf-8") as file:
                this = file.read().strip()  # how the list names this computer, if it does
        except OSError:
            this = None
        return [(entry["host"], int(entry.get("port") or 22))
                for name, entry in saved.items() if name != this]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def ask_machine(default):
    """A machine's name or address, typed at a question."""
    while True:
        host = ask("Which machine?", default=default)
        if host and not any(c.isspace() for c in host) and "/" not in host:
            return host
        complain("That does not look like a name or an address, such as pi.local or"
                 " 192.168.1.5.")


def pick_port():
    """Ask which port to try as well, offering none and the usual ones. Other is typed."""
    index = choose("Try a port too?", [(label, text) for _, label, text in PORTS]
                   + [("Other", "type a port number")])
    if index < len(PORTS):
        return PORTS[index][0]
    while True:
        try:
            port = int(ask("Which port?"))
            if 1 <= port <= 65535:
                return port
        except ValueError:
            pass
        complain("The port is a number from 1 to 65535, such as 22.")


def pick_machine():
    """Ask which machine to check, offering those checked lately, those saved in copyto and
    the router. One that is typed is asked for a port as well."""
    offered, seen = [], set()
    for n, (host, port) in enumerate(recent()):
        when = "checked last" if n == 0 else "checked before"
        offered.append((host, port, f"{when}, port {port}" if port else f"{when}, no port"))
        seen.add(host)
    for host, port in copyto_machines():
        if host not in seen:
            offered.append((host, port, f"saved in copyto, port {port}"))
            seen.add(host)
    out = way_out()
    gateway = out[0] if out else None
    if gateway and gateway not in seen:
        offered.append((gateway, None, "the router this computer connects through"))
    if offered:
        index = choose("Which machine?", [(host, text) for host, _, text in offered]
                       + [("Another machine", "type its name or address")])
        if index < len(offered):
            return offered[index][:2]
    return ask_machine(gateway), pick_port()


def port_number(text, example):
    """`text` as a port, a number from 1 to 65535; otherwise reach says what a port is
    and stops."""
    try:
        port = int(text)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    sys.exit(f"reach: the port is a number from 1 to 65535, such as {example},"
             f" not '{text}'.")


def machine(args, usage):
    """The machine to check, as (name or address, port or None): from `args`, which hold
    one and perhaps the other. Without them it is picked, unless there is no terminal to
    pick on, when `usage` says what should have been typed."""
    if len(args) > 2:
        sys.exit(usage)
    if args:
        return args[0], port_number(args[1], "22") if len(args) == 2 else None
    if not sys.stdin.isatty():
        sys.exit(usage)
    return pick_machine()


# ---------------------------------------------------------------- commands


def cmd_check(args, usage="usage: reach check <machine> [<port>]"):
    host, port = machine(args, usage)
    found = check(host, port)
    remember(host, port)
    return conclude(found)


def cmd_help(_):
    print(__doc__.strip())
    return 0


# The menu, in order: command word, label, note.
COMMANDS = [
    ("check", "Check a machine", "reach check", cmd_check),
    ("me", "Is it this computer?", "reach me", cmd_me),
    ("wait", "Wait until it is up", "reach wait", cmd_wait),
    ("help", "Help", "reach help", cmd_help),
]


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        return cmd_help([])
    commands = {word: run_command for word, _, _, run_command in COMMANDS}
    if argv and argv[0] in commands:
        return commands[argv[0]](argv[1:])
    if argv and argv[0].startswith("-"):
        complain(f"reach: no option called '{argv[0]}' (see `reach help`)")
        return 2
    if argv:  # a machine named on its own: `reach pi.local 22`
        return cmd_check(argv, "usage: reach <machine> [<port>]")
    if not sys.stdin.isatty():
        return cmd_help([])
    picked = choose("reach", [(label, how) for _, label, how, _ in COMMANDS])
    return COMMANDS[picked][3]([])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Cancelled:
        sys.exit(0)
