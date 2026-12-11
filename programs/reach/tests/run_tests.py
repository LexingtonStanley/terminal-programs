#!/usr/bin/env python3
"""Try reach from end to end in a pretend terminal, without a network.

    python3 programs/reach/tests/run_tests.py            run every test
    python3 programs/reach/tests/run_tests.py --show <test name>
                                                          also print the screen after

Each test gets a throwaway home folder. ping, getent and ip are swapped for stand-ins in
tests/ (fake_ping, fake_getent and fake_ip) that answer as each test sets up. Every port
reach tries is on this computer alone: the tests listen on 127.0.0.1 themselves, so
nothing leaves the machine, and nothing on it is changed.
"""

import json
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "reach.py"
# The shared pretend terminal, in tests/ at the top of the repository.
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "tests/terminal.py").exists()) / "tests"))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

GATEWAY, ADDRESS = "192.168.1.1", "192.168.1.20"  # the network reach is told it is on
TESTS = []


def test(run):
    TESTS.append(run)
    return run


class Port:
    """A port of this computer for a test to use, as `port.number`.

        with Port.listening() as port:   something listens on it, so it is open
        with Port.refusing() as port:    nothing does, so a connection is refused
        with Port.silent() as port:      a connection is neither answered nor refused

    A silent port is a listener whose tiny queue of connections is already full. This
    computer then quietly drops any further ones, as a firewall in the way would.
    """

    def __init__(self, backlog=5):
        self.make_socket(backlog)
        self.held = None  # the connection that fills a silent port's queue

    def make_socket(self, backlog):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", getattr(self, "number", 0)))  # the same port again
        self.server.listen(backlog)
        self.number = self.server.getsockname()[1]

    @classmethod
    def listening(cls):
        return cls()

    @classmethod
    def refusing(cls):
        port = cls()
        port.server.close()
        return port

    @classmethod
    def silent(cls):
        port = cls(backlog=0)
        port.held = socket.create_connection(("127.0.0.1", port.number))
        return port

    def open(self):
        """Start listening on the port, for a test that has it open part-way through."""
        self.make_socket(5)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.held:
            self.held.close()
        self.server.close()


class Sandbox:
    """A throwaway home folder, working folder and set of stand-ins."""

    def __init__(self, folder):
        self.home = folder / "home"  # reach's own folder of checked machines is in here
        self.here = folder / "here"  # the folder reach is started in
        self.bin = folder / "bin"  # the stand-ins; the PATH is what reach searches
        self.path = f"{self.bin}:/usr/bin:/bin"
        self.log = folder / "calls"  # what the stand-ins were each asked to do
        self.answers = folder / "answers.json"  # how the stand-ins answer
        self.recent = self.home / ".local" / "share" / "reach" / "recent.json"
        for part in (self.home, self.here, self.bin):
            part.mkdir()
        for stand_in in ("ping", "getent", "ip"):
            shutil.copy(HERE / f"fake_{stand_in}", self.bin / stand_in)
            (self.bin / stand_in).chmod(0o755)  # whatever the permissions of the original
        shutil.copy(HERE / "fake_tool.py", self.bin / "fake_tool.py")
        # The network as the stand-ins describe it, until a test says otherwise: every
        # name belongs to this computer, which answers pings, behind a gateway that does too.
        self.set(
            ip={"192.0.2.1": f"192.0.2.1 via {GATEWAY} dev wlan0 src {ADDRESS} uid 1000",
                "default": f"<address> dev wlan0 src {ADDRESS} uid 1000"},
            ping={GATEWAY: "up", "127.0.0.1": "up"},
            getent={"pi.local": ["127.0.0.1"], "example.com": ["127.0.0.1"]},
        )

    def set(self, **answers):
        """How the stand-ins answer from now on: ping={...}, getent={...} or ip={...}."""
        saved = {"ping": {}, "getent": {}, "ip": {}}
        if self.answers.exists():
            saved = json.loads(self.answers.read_text())
        for name, answer in answers.items():
            saved[name].update(answer)
        self.answers.write_text(json.dumps(saved))

    def hide(self, program):
        """Make way for a test of `program` not being installed: the real one, which is
        on this computer too, is left off the PATH along with its stand-in."""
        (self.bin / program).unlink()
        (self.bin / "python3").symlink_to(sys.executable)  # the other stand-ins run on it
        self.path = str(self.bin)

    def environment(self):
        return {"PATH": self.path, "HOME": str(self.home),
                "TERM": "xterm-256color", "LANG": "C.UTF-8",
                "REACH_TEST_LOG": str(self.log), "REACH_TEST_ANSWERS": str(self.answers)}

    def start(self, *args):
        return Terminal([sys.executable, str(PROGRAM), *args], self.here, self.environment())

    def run(self, *args):
        """Run a reach command that asks no questions, and return (status, output)."""
        done = subprocess.run(
            [sys.executable, str(PROGRAM), *args], cwd=self.here, env=self.environment(),
            capture_output=True, text=True, stdin=subprocess.DEVNULL,
        )
        return done.returncode, done.stdout + done.stderr

    def calls(self, program=None):
        """What reach asked of the stand-ins, one call on a line, in order."""
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return [call for call in calls if program is None or call.startswith(program + " ")]


def checked(sandbox, *args):
    """Run a check that passes, as a person who has typed its machine would."""
    status, output = sandbox.run(*args)
    assert status == 0, output


# ------------------------------------------------------------------ the menu


@test
def the_menu_shows_each_command_and_runs_the_one_picked(sandbox):
    term = sandbox.start()
    for label, command in [
        ("Check a machine", "reach check"),
        ("Is it this computer?", "reach me"),
        ("Wait until it is up", "reach wait"),
        ("Help", "reach help"),
    ]:
        term.expect(label)
        assert re.search(rf"{re.escape(label)}\s+{re.escape(command)}", term.text), label
    assert "> Check a machine" in term.text, "checking a machine comes first"
    for _ in range(3):
        term.down()
    term.expect("> Help")
    term.enter()
    assert term.finish() == 0, term.text
    assert "reach wait <machine>" in term.text


@test
def escape_backs_out_of_the_menu(sandbox):
    term = sandbox.start()
    term.expect("Check a machine")
    term.type("\x1b")
    assert term.finish() == 0, term.text
    assert "Ping" not in term.text


@test
def q_backs_out_of_a_question(sandbox):
    term = sandbox.start("check")
    term.expect("Which machine?")
    term.type("q")
    assert term.finish() == 0, term.text
    assert "Ping" not in term.text


@test
def ctrl_c_quits_from_a_menu(sandbox):
    term = sandbox.start("check")
    term.expect("Which machine?")
    term.type("\x03")
    assert term.finish() == 130, term.text


@test
def typed_alone_on_a_new_computer_checks_the_router(sandbox):
    term = sandbox.start()
    term.answer_by_entering("Check a machine")
    term.expect("Another machine")  # the machine menu has been drawn
    assert re.search(rf"> {GATEWAY}\s+the router this computer connects through", term.text), term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert term.visible.splitlines() == [
        GATEWAY,
        "  Ping      3 of 3 answered, 2.0 ms",
        f"Up: {GATEWAY} answers.",
    ], term.visible


@test
def another_machine_is_typed_and_its_port_chosen(sandbox):
    with Port.listening() as port:
        term = sandbox.start("check")
        term.expect("Which machine?")
        term.down()
        term.expect("> Another machine")
        term.enter()
        term.expect(f"Which machine? [{GATEWAY}]")  # the router is the answer offered
        term.type("pi.local\r")
        term.expect("Try a port too?")
        term.expect("type a port number")  # the port menu has been drawn
        assert "> None" in term.text, "trying no port should be the answer offered"
        for _ in range(5):
            term.down()
        term.expect("> Other")
        term.enter()
        term.expect("Which port?")
        term.type("ssh\r")
        term.expect("The port is a number from 1 to 65535")
        term.type(f"{port.number}\r")
        term.expect(f"Port {port.number}")
        assert term.finish() == 0, term.text
        assert f"Up, and port {port.number} is open." in term.text, term.text
    assert json.loads(sandbox.recent.read_text()) == [["pi.local", port.number]]


@test
def a_machine_that_is_no_name_is_asked_about_again(sandbox):
    term = sandbox.start("check")
    term.expect("Which machine?")
    term.down()
    term.enter()
    term.expect("Which machine? [")
    term.type("not a name\r")
    term.expect("That does not look like a name or an address")
    term.type("pi.local\r")
    term.expect("ssh: logging in and copying files")  # the port menu has been drawn
    term.type("\x1b")
    assert term.finish() == 0, term.text


# ------------------------------------------------------------------ machines offered


@test
def a_machine_checked_lately_is_offered_first(sandbox):
    checked(sandbox, "pi.local")
    term = sandbox.start()
    term.answer_by_entering("Check a machine")
    term.expect("checked last, no port")  # the machine menu is being drawn
    term.expect("the router this computer connects through")  # and has been, down to here
    assert re.search(r"> pi\.local\s+checked last, no port", term.text), term.text
    assert re.search(rf"{GATEWAY}\s+the router this computer connects through", term.text), term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert "Up: pi.local answers." in term.text
    assert "Try a port" not in term.text, "a machine picked from the list asks nothing further"


@test
def a_port_checked_lately_is_offered_with_its_machine(sandbox):
    with Port.listening() as port:
        checked(sandbox, "pi.local", str(port.number))
    term = sandbox.start("check")
    term.expect(f"checked last, port {port.number}")  # the machine menu has been drawn
    assert re.search(rf"> pi\.local\s+checked last, port {port.number}", term.text), term.text
    term.type("q")
    assert term.finish() == 0, term.text


@test
def the_machine_checked_most_recently_comes_first_and_eight_are_kept(sandbox):
    for n in range(1, 10):
        sandbox.set(getent={f"machine{n}.local": ["127.0.0.1"]})
        checked(sandbox, f"machine{n}.local")
    assert json.loads(sandbox.recent.read_text()) == [
        [f"machine{n}.local", None] for n in range(9, 1, -1)
    ]
    term = sandbox.start("check")
    term.expect("machine2.local")  # the machine menu has been drawn
    assert re.search(r"> machine9\.local\s+checked last", term.text), term.text
    assert "machine2.local" in term.text and "machine1.local" not in term.text, term.text
    term.type("q")
    assert term.finish() == 0, term.text


@test
def machines_saved_in_copyto_are_offered_with_their_port(sandbox):
    saved = sandbox.home / ".config" / "copyto"
    saved.mkdir(parents=True)
    (saved / "machines.json").write_text(json.dumps({"machines": {
        "pi": {"host": "pi.local", "user": "pi", "port": 22},
        "nas": {"host": "nas.local", "user": "me", "port": 2222},
        "laptop": {"host": "laptop.local", "user": "lex"},
    }}))
    (saved / "this").write_text("laptop\n")  # copyto's name for this computer
    term = sandbox.start("check")
    term.expect("saved in copyto, port 2222")  # the machine menu has been drawn, down to nas
    assert re.search(r"pi\.local\s+saved in copyto, port 22", term.text), term.text
    assert re.search(r"nas\.local\s+saved in copyto, port 2222", term.text), term.text
    assert "laptop.local" not in term.text, "this computer is left out, as copyto leaves it"
    term.down()
    term.expect("> nas.local")
    term.enter()
    term.expect("nas.local, port 2222")
    assert term.finish() == 1, term.text  # no machine of that name on this network
    assert "Try a port" not in term.text, "copyto has already said which port"


# ------------------------------------------------------------------ checking a machine


@test
def a_machine_that_answers_is_up(sandbox):
    status, output = sandbox.run("pi.local")
    assert status == 0, output
    assert output.splitlines() == [
        "pi.local",
        "  Name      127.0.0.1",
        "  Ping      3 of 3 answered, 2.0 ms",
        "Up: pi.local answers.",
    ], output
    assert sandbox.calls() == [
        "getent ahosts pi.local", "ping -c 3 -i 0.4 -W 1 127.0.0.1",
    ], "three pings and nothing else: the router is only asked when nothing answers"


@test
def an_address_is_not_looked_up(sandbox):
    status, output = sandbox.run("127.0.0.1")
    assert status == 0, output
    assert "Name" not in output, output
    assert sandbox.calls() == ["ping -c 3 -i 0.4 -W 1 127.0.0.1"], sandbox.calls()


@test
def an_open_port_shows_a_machine_can_be_got_to(sandbox):
    with Port.listening() as port:
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 0, output
    assert re.search(rf"Port {port.number}\s+open, [\d.]+ ms", output), output
    assert f"Up, and port {port.number} is open." in output, output


@test
def a_closed_port_shows_the_machine_is_on(sandbox):
    with Port.refusing() as port:
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 1, output
    assert re.search(rf"Port {port.number}\s+closed: nothing is listening on it", output), output
    assert f"pi.local is up, but nothing is listening on port {port.number}." in output, output
    assert "Start the program that should answer on the port" in output, output


@test
def a_port_that_never_answers_is_said_so(sandbox):
    with Port.silent() as port:
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 1, output
    assert re.search(rf"Port {port.number}\s+no answer", output), output
    assert f"pi.local is up, but port {port.number} gives no answer." in output, output
    assert "may be blocking the port" in output, output


@test
def a_machine_that_answers_no_ping_but_opens_its_port_is_up(sandbox):
    sandbox.set(ping={"127.0.0.1": "down"})
    with Port.listening() as port:
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 0, output
    assert "  Ping      no answer" in output, output
    assert (f"Up: pi.local does not answer a ping, but port {port.number} is open."
            in output), output


@test
def a_machine_that_does_not_answer(sandbox):
    sandbox.set(ping={"127.0.0.1": "down"})
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert output.splitlines() == [
        "pi.local",
        "  Name      127.0.0.1",
        "  Ping      no answer",
        "pi.local does not answer a ping.",
        "  It may be off or asleep, or it may not answer pings. Try one of its ports:"
        " `reach pi.local 22`.",
        f"  The router at {GATEWAY} answers, so this computer's own connection is fine.",
    ], output
    assert sandbox.calls("ping") == [
        "ping -c 3 -i 0.4 -W 1 127.0.0.1", f"ping -c 3 -i 0.4 -W 1 {GATEWAY}",
    ], sandbox.calls("ping")


@test
def a_machine_that_does_not_answer_at_all(sandbox):
    sandbox.set(ping={"127.0.0.1": "down"})
    with Port.silent() as port:
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 1, output
    assert f"pi.local does not answer: not to a ping, nor on port {port.number}." in output, output
    assert "a firewall may be dropping everything" in output, output


@test
def when_ping_is_not_allowed_to_send(sandbox):
    # As on a locked-down system: ping runs, but cannot send anything.
    sandbox.set(ping={"127.0.0.1": "refused", GATEWAY: "refused"})
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert "  Ping      could not be sent: socket: Operation not permitted;" in output, output
    assert "Could not tell whether pi.local is up." in output, output
    assert "Try a port instead: `reach pi.local 22`." in output, output
    assert "sudo apt install --reinstall iputils-ping" in output, output
    assert "does not answer a ping" not in output, f"the machine was never asked: {output}"
    with Port.listening() as port:  # a port needs no ping, and still shows it is on
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 0 and f"Up: port {port.number} is open." in output, output


@test
def a_name_nobody_knows(sandbox):
    sandbox.set(getent={"pi.local": []})
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert output.splitlines() == [
        "pi.local",
        "  Name      not found",
        "Not reachable: no address was found for pi.local.",
        "  Check the name is right, or use the machine's address instead.",
        f"  The router at {GATEWAY} answers, so this computer's own connection is fine.",
    ], output
    assert sandbox.calls("ping") == [f"ping -c 3 -i 0.4 -W 1 {GATEWAY}"], "only the router is pinged"


@test
def when_the_router_does_not_answer_either(sandbox):
    sandbox.set(ping={GATEWAY: "down", "127.0.0.1": "down"})
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert (f"  The router at {GATEWAY} does not answer a ping either, so the trouble may be"
            " with this computer's own connection. Try `reach me`.") in output, output


@test
def a_name_server_that_does_not_answer(sandbox):
    sandbox.set(getent={"pi.local": "sleep"})
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert "  Name      the name server did not answer" in output, output
    assert "Run `reach me` to check this computer's connection." in output, output


@test
def the_other_kind_of_address_is_tried_when_the_first_is_silent(sandbox):
    # example.com has an IPv6 address and an IPv4 one; the IPv6 one is silent here.
    sandbox.set(getent={"example.com": ["2001:db8::10", "127.0.0.1"]}, ping={"2001:db8::10": "down"})
    status, output = sandbox.run("example.com")
    assert status == 0, output
    assert output.splitlines() == [
        "example.com",
        "  Name      2001:db8::10   (and 1 more)",
        "  Ping      no answer",
        "  Ping      127.0.0.1: 3 of 3 answered, 2.0 ms",
        "Up: example.com answers.",
    ], output


@test
def without_ping_it_says_how_to_get_it(sandbox):
    sandbox.hide("ping")
    status, output = sandbox.run("pi.local")
    assert status == 1, output
    assert ("reach: ping is not installed, so machines cannot be pinged."
            " On Ubuntu: sudo apt install iputils-ping.") in output, output
    assert "Could not tell whether pi.local is up." in output, output
    with Port.listening() as port:  # a port can still show that the machine is on
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 0, output
    assert f"Up: port {port.number} is open." in output, output
    assert output.count("ping is not installed") == 1, "said once, though missed twice"
    with Port.silent() as port:  # and a port that stays silent says only that
        status, output = sandbox.run("pi.local", str(port.number))
    assert status == 1, output
    assert f"pi.local does not answer on port {port.number}." in output, output
    assert "a port is all that can be tried" in output, output
    assert "Meanwhile, try a port" not in output, f"a port has just been tried: {output}"


# ------------------------------------------------------------------ this computer


@test
def this_computer_when_everything_works(sandbox):
    with Port.listening() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 0, output
    assert re.search(rf"Outside   example\.com answers on port {port.number}, [\d.]+ ms", output), output
    assert [line for line in output.splitlines() if "Outside" not in line] == [
        "This computer",
        f"  Address   {ADDRESS} on wlan0",
        f"  Router    {GATEWAY} answers, 2.0 ms",
        "  Names     example.com is found",
        "Your connection works.",
    ], output


@test
def a_router_that_does_not_answer_ping_is_no_trouble(sandbox):
    sandbox.set(ping={GATEWAY: "down"})
    with Port.listening() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 0, output
    assert f"  Router    {GATEWAY} does not answer a ping" in output, output
    assert "Your connection works." in output, output
    assert "some routers are set not to" in output, output


@test
def this_computer_when_it_is_not_connected(sandbox):
    sandbox.set(ip={"192.0.2.1": "", "2001:db8::1": ""})  # no way out of either kind
    status, output = sandbox.run("me")
    assert status == 1, output
    assert output.splitlines() == [
        "This computer",
        "  Address   none: this computer is not connected to a network",
        "Not connected.",
        "  Check that Wi-Fi is turned on or the cable is plugged in, then run"
        " `reach me` again.",
    ], output


@test
def this_computer_when_names_are_not_found(sandbox):
    sandbox.set(getent={"example.com": []})
    status, output = sandbox.run("me")
    assert status == 1, output
    assert "  Names     not found" in output, output
    assert ("No address was found for example.com, so names are not being looked up."
            in output), output
    assert "Restart the router, then run `reach me` again." in output, output


@test
def this_computer_when_nothing_outside_answers(sandbox):
    with Port.silent() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 1, output
    assert (f"Outside   example.com does not answer on port {port.number}" in output), output
    assert f"example.com was found, but does not answer on port {port.number}." in output, output
    assert "The internet connection may be down, or the network may block that site." in output, output


@test
def this_computer_when_the_outside_refuses(sandbox):
    with Port.refusing() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 1, output
    assert f"example.com refuses the connection on port {port.number}" in output, output
    assert "the network may want you to sign in first" in output, output


@test
def me_still_checks_names_when_the_router_is_silent(sandbox):
    sandbox.set(ping={GATEWAY: "down"})
    with Port.silent() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 1, output
    assert "and the router does not answer either." in output, output
    assert "Check the router" in output, output


@test
def this_computer_on_a_network_with_no_way_out(sandbox):
    # Everything is on one network, with no router in between.
    sandbox.set(ip={"192.0.2.1": "<address> dev eth0 src 192.168.1.5 uid 1000"})
    with Port.refusing() as port:
        status, output = sandbox.run("me", "example.com", str(port.number))
    assert status == 1, output
    assert output.splitlines() == [
        "This computer",
        "  Address   192.168.1.5 on eth0",
        "  Router    none: this network has no way to other networks",
        f"  Names     example.com is found",
        f"  Outside   example.com refuses the connection on port {port.number}",
        "This network has no way to other networks, so they cannot be reached from here.",
        "  Check this connection's settings, or join another network.",
    ], output
    assert sandbox.calls("ping") == [], "nothing is pinged"


# ------------------------------------------------------------------ waiting


@test
def wait_checks_until_the_machine_answers(sandbox):
    sandbox.set(ping={"127.0.0.1": ["down", "up"]})
    term = sandbox.start("wait", "pi.local")
    term.expect("Waiting for pi.local. Ctrl-C stops.")
    term.expect("s: not answering yet")
    term.expect("pi.local is up after")
    assert term.finish() == 0, term.text
    assert "already" not in term.text, term.text
    assert [call for call in sandbox.calls("ping")] == [
        "ping -c 1 -i 0.4 -W 1 127.0.0.1", "ping -c 1 -i 0.4 -W 1 127.0.0.1",
    ], "one ping at a time while waiting"
    assert json.loads(sandbox.recent.read_text()) == [["pi.local", None]]


@test
def wait_until_a_port_opens(sandbox):
    with Port.refusing() as port:
        term = sandbox.start("wait", "127.0.0.1", str(port.number))
        term.expect(f"answering, but port {port.number} is not open yet")
        port.open()
        term.expect(f"127.0.0.1 answers on port {port.number} after")
        assert term.finish() == 0, term.text


@test
def wait_when_the_machine_is_up_already(sandbox):
    term = sandbox.start("wait", "pi.local")
    term.expect("pi.local is up already.")
    assert term.finish() == 0, term.text
    assert "not answering yet" not in term.text, term.text


@test
def ctrl_c_stops_waiting(sandbox):
    sandbox.set(ping={"127.0.0.1": "down"})
    term = sandbox.start("wait", "pi.local")
    term.expect("not answering yet")
    term.type("\x03")
    assert term.finish() == 130, term.text
    assert "Stopped waiting after" in term.text and "pi.local" in term.text.split("Stopped waiting")[1], term.text


@test
def wait_without_a_terminal_needs_a_machine(sandbox):
    status, output = sandbox.run("wait")
    assert status == 1, output
    assert "usage: reach wait <machine> [<port>]" in output, output


# ------------------------------------------------------------------ other commands


@test
def help_works_without_a_terminal(sandbox):
    status, output = sandbox.run("help")
    assert status == 0 and "reach wait <machine>" in output, output
    status, output = sandbox.run("--help")
    assert status == 0 and "reach me" in output, output
    status, output = sandbox.run()  # no terminal: no menu, the help instead
    assert status == 0 and "reach check" in output, output


@test
def check_without_a_terminal_needs_a_machine(sandbox):
    status, output = sandbox.run("check")
    assert status == 1, output
    assert "usage: reach check <machine> [<port>]" in output, output


@test
def a_port_that_is_not_a_number_says_what_a_port_is(sandbox):
    status, output = sandbox.run("pi.local", "ssh")
    assert status == 1, output
    assert "the port is a number from 1 to 65535, such as 22, not 'ssh'." in output, output
    status, output = sandbox.run("pi.local", "70000")
    assert status == 1 and "from 1 to 65535" in output, output


@test
def an_unknown_option_and_too_many_words_are_errors(sandbox):
    status, output = sandbox.run("--nope")
    assert status == 2 and "no option called '--nope' (see `reach help`)" in output, output
    status, output = sandbox.run("pi.local", "22", "extra")
    assert status == 1 and "usage: reach <machine> [<port>]" in output, output


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="reach-test-") as folder:
                run(Sandbox(pathlib.Path(folder)))
            print(f"ok     {run.__name__}")
        except AssertionError as error:
            failed += 1
            print(f"FAILED {run.__name__}\n{error}\n")
    if show:
        print("---- screen ----")
        print(repr(terminal.LAST_SCREEN))
    print(f"{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
