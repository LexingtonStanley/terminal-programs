#!/usr/bin/env python3
"""Try copyto from end to end in a pretend terminal, without a network or a second machine.

    python3 tests/run_tests.py            run every test
    python3 tests/run_tests.py --show <test name>
                                          also print the pretend screen afterwards

scp is the real one. Its ssh is swapped for tests/fake_ssh, which runs the far end
of every copy on this computer, inside a temporary folder that is thrown away after.
"""

import fcntl
import getpass
import json
import os
import pathlib
import pty
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "copyto.py"
ROWS, COLUMNS = 30, 120
TESTS = []
LAST_SCREEN = ""
SFTP_SERVER = None
REAL_SCP = None


def test(run):
    TESTS.append(run)
    return run


def copies(run):
    """Mark a test that really copies files, so it can be skipped when sftp-server is missing."""
    run.copies_files = True
    return run


def put(folder, files):
    """Make `files` ({relative name: text}) inside `folder`."""
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def contents(folder):
    """Every file under `folder`, as {relative name: text}."""
    return {
        str(path.relative_to(folder)): path.read_text()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def find_sftp_server():
    """The sftp-server that does the far end of the copies, or None if there is none."""
    candidates = [
        os.environ.get("SFTP_SERVER"),
        "/usr/lib/openssh/sftp-server",
        "/usr/libexec/openssh/sftp-server",
        "/usr/lib/ssh/sftp-server",
        "/usr/libexec/sftp-server",
    ]
    return next((path for path in candidates if path and os.path.exists(path)), None)


def check_needed_programs():
    """Fail early, and with a reason, when scp is not installed."""
    global SFTP_SERVER, REAL_SCP
    REAL_SCP = shutil.which("scp")
    SFTP_SERVER = find_sftp_server()
    if not REAL_SCP:
        sys.exit("The tests need scp (on Ubuntu: sudo apt install openssh-client)")


def scp(*arguments):
    """The command as copyto prints it."""
    return shlex.join(["scp", *arguments])


class Terminal:
    """A copyto process attached to a pretend terminal of its own."""

    def __init__(self, args, sandbox, rows=ROWS):
        global LAST_SCREEN
        pid, self.master = pty.fork()
        if pid == 0:
            # copyto itself. A terminal from pty.fork() is its controlling terminal,
            # so keys such as Ctrl-C reach it the way they would in real use.
            try:
                settings = termios.tcgetattr(0)
                # Set it up the way a fresh terminal window is, whatever the terminal
                # the tests were started from: typed keys echo, Enter ends a line, and
                # each new line starts at the left edge.
                settings[0] |= termios.ICRNL
                settings[0] &= ~termios.INLCR
                settings[1] |= termios.OPOST | termios.ONLCR
                settings[1] &= ~(termios.OCRNL | termios.ONLRET | termios.ONOCR)
                settings[3] |= termios.ISIG | termios.ICANON | termios.ECHO
                termios.tcsetattr(0, termios.TCSANOW, settings)
                os.chdir(sandbox.here)
                command = [sys.executable, str(PROGRAM), *args]
                os.execve(command[0], command, sandbox.environment())
            except BaseException:
                os._exit(127)
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, COLUMNS, 0, 0))
        self.process = pid
        self.screen, self.closed = "", False

    def _read(self, wait):
        """Add whatever copyto has printed to the screen. False once it has all been read."""
        if not self.closed and select.select([self.master], [], [], wait)[0]:
            try:
                data = os.read(self.master, 65536)
            except OSError:  # Linux reports a closed terminal as an error
                data = b""
            self.screen += data.decode(errors="replace")
            self.closed = not data
            global LAST_SCREEN
            LAST_SCREEN = self.screen
        return not self.closed

    def expect(self, text):
        """Wait until `text` has appeared on the screen."""
        deadline = time.monotonic() + 15
        while text not in self.screen:
            if self.closed or time.monotonic() > deadline:
                raise AssertionError(f"copyto never showed {text!r}. Screen:\n{self.text}")
            self._read(0.05)

    @property
    def text(self):
        """The screen as a person sees it: without the colour and cursor codes."""
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.screen)

    @property
    def visible(self):
        """The lines left on the pretend terminal once its codes have been acted on."""
        lines = rendered(self.screen)
        while lines and not lines[-1].strip():  # the cursor may have passed over blank rows below
            lines.pop()
        return "\n".join(line.rstrip() for line in lines)

    def type(self, text):
        os.write(self.master, text.encode())

    def enter(self):
        self.type("\r")

    def down(self):
        self.type("\x1b[B")

    def up(self):
        self.type("\x1b[A")

    def answer_by_entering(self, *questions):
        """Press Enter at each of `questions` in turn, taking the answer offered."""
        for question in questions:
            self.expect(question)
            self.enter()

    def finish(self):
        """Wait for copyto to end and return its exit status."""
        deadline = time.monotonic() + 15
        while self._read(0.2):
            if time.monotonic() > deadline:
                raise AssertionError(f"copyto did not end. Screen:\n{self.screen}")
        return os.waitstatus_to_exitcode(os.waitpid(self.process, 0)[1])

    def stop(self):
        """Make sure nothing is left running after a failed test."""
        try:
            os.kill(self.process, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.process, 0)
        os.close(self.master)


def rendered(raw):
    """Work out what a terminal shows for `raw`, for the handful of codes copyto uses."""
    lines, row, col = [""], 0, 0
    for token in re.findall(r"\x1b\[[0-9;?]*[A-Za-z]|\r|\n|[^\x1b\r\n]", raw):
        if token.startswith("\x1b["):
            count = int(token[2:-1] or 1) if token[-1] in "FAK" else 0
            if token[-1] == "F":  # to the start of the line `count` lines up
                row, col = max(0, row - count), 0
            elif token[-1] == "A":  # `count` lines up
                row = max(0, row - count)
            elif token[-1] == "K":  # clear the rest of the line
                lines[row] = lines[row][:col]
        elif token == "\r":
            col = 0
        elif token == "\n":
            row += 1
            while len(lines) <= row:
                lines.append("")
        else:
            lines[row] = lines[row][:col].ljust(col) + token + lines[row][col + 1:]
            col += 1
    return lines


class Sandbox:
    """A throwaway home folder, working folder and far machine."""

    def __init__(self, root):
        self.home = root / "home"  # this computer's home folder, with copyto's saved machines
        self.here = root / "here"  # the folder copyto is started in
        self.remote = root / "far side"  # the other machine's home folder
        self.hosts = root / "hosts"  # home folders for machines that have one of their own
        self.log = root / "ssh calls"
        self.yazi_log = root / "yazi calls"
        self.queued_picks = root / "picks"
        self.bin = root / "bin"
        self.saved = self.home / ".config" / "copyto" / "machines.json"
        for folder in (self.home, self.here, self.remote, self.hosts):
            folder.mkdir(parents=True)
        self.bin.mkdir()
        # scp, ssh and yazi are swapped for stand-ins; the PATH is what copyto searches.
        # Until a test queues picks, yazi picks nothing, so every path is typed.
        for stand_in in ("scp", "ssh", "yazi"):
            shutil.copy(HERE / f"fake_{stand_in}", self.bin / stand_in)
            (self.bin / stand_in).chmod(0o755)  # whatever the permissions of the original

    def environment(self):
        keep = ("PATH", "USER", "LOGNAME")
        environment = {name: value for name, value in os.environ.items() if name in keep}
        environment.update(
            PATH=f"{self.bin}:{os.environ['PATH']}",
            HOME=str(self.home),
            TERM="xterm-256color",
            LANG="C.UTF-8",
            COPYTO_TEST_LOG=str(self.log),
            COPYTO_TEST_REMOTE=str(self.remote),
            COPYTO_TEST_HOSTS=str(self.hosts),
            COPYTO_TEST_SCP=REAL_SCP,
            COPYTO_TEST_SSH=str(self.bin / "ssh"),
            COPYTO_TEST_PICKS=str(self.queued_picks),
            COPYTO_TEST_YAZI_LOG=str(self.yazi_log),
            SFTP_SERVER=SFTP_SERVER or "",
        )
        return environment

    def picks(self, *answers):
        """What yazi picks each time it opens, in turn: lists of names in the folder it
        opens in, with [] for leaving it without a pick."""
        self.queued_picks.write_text(json.dumps(answers))

    def yazi_calls(self):
        """The folders yazi was opened in, in turn."""
        return self.yazi_log.read_text().splitlines() if self.yazi_log.exists() else []

    def machine(self, name="pi", **settings):
        """Save a machine; anything left out is the usual setting."""
        fields = {"host": "pi.local", "user": "pi", "port": 22, "key": None, "remote_dir": "~"}
        saved = {}
        if self.saved.exists():
            saved = json.loads(self.saved.read_text())
        saved.setdefault("machines", {})[name] = fields | settings
        self.saved.parent.mkdir(parents=True, exist_ok=True)
        self.saved.write_text(json.dumps(saved))

    def far_machine(self, host, this=None, machines=None, copyto=False):
        """A home folder of its own for the machine at `host`, rather than the shared
        far side. `this`, `machines` and `copyto` set up what copyto has there."""
        home = self.hosts / host
        saved = home / ".config" / "copyto"
        saved.mkdir(parents=True)
        if this:
            (saved / "this").write_text(this + "\n")
        if machines is not None:
            (saved / "machines.json").write_text(
                machines if isinstance(machines, str) else json.dumps({"machines": machines})
            )
        if copyto:
            put(home / ".local" / "bin", {"copyto": "#!/bin/sh\n"})
            (home / ".local" / "bin" / "copyto").chmod(0o755)
        return home

    def cut_off(self, host):
        """Make the machine at `host` impossible to reach."""
        (self.hosts / f"{host}.down").touch()

    def this_is(self, name, **settings):
        """Save this computer as `name`, as `copyto share` does the first time."""
        self.machine(name, **settings)
        (self.saved.parent / "this").write_text(name + "\n")

    def start(self, *args, rows=ROWS):
        return Terminal(args, self, rows=rows)

    def run(self, *args):
        """Run a copyto command that asks no questions, and return (status, output)."""
        done = subprocess.run(
            [sys.executable, str(PROGRAM), *args],
            cwd=self.here,
            env=self.environment(),
            capture_output=True,
            text=True,
        )
        return done.returncode, done.stdout + done.stderr

    def ssh_calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


def start_sending(term, path):
    """Choose to copy with a machine, pick the first one, choose to send, and type the
    path to send."""
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("From (on this computer")
    term.type(path + "\r")


def say_yes_to_overwriting(term, *names):
    """Check that copyto names what is there already, then answer Yes. Yes comes first,
    and the answer offered is the one below it: No, or Cancel when nothing would be left."""
    term.expect("Overwrite")
    question = term.text.split("Already there:")[-1]
    assert all(name in question for name in names), term.text
    assert "> Yes" not in question, "Yes must not be the answer offered"
    term.up()
    term.expect("> Yes")
    term.enter()


def start_fetching(term, path):
    """Choose to copy with a machine, pick the first one, choose to fetch, and type the
    path on it."""
    term.answer_by_entering("What")
    term.expect("Machine")
    term.enter()
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("From (on pi)")
    term.type(path + "\r")


# ------------------------------------------------------------------ questions


@test
def offers_to_add_a_machine_when_none_are_saved(sandbox):
    term = sandbox.start()
    term.answer_by_entering("What")  # copy with a machine
    term.expect("Add one now?")
    term.type("n")
    assert term.finish() == 0, term.text
    assert not sandbox.saved.exists(), "nothing should have been saved"


@test
def asks_what_to_do_first(sandbox):
    term = sandbox.start()
    for label, command in [
        ("Copy to, from or within a machine", "scp, or cp over ssh"),
        ("Move to, from or within a machine", "scp then delete the original, or mv over ssh"),
        ("Copy on this computer", "cp"),
        ("Move on this computer", "mv"),
    ]:
        term.expect(label)
        assert re.search(rf"{label}\s+{re.escape(command)}", term.text), label
    assert "> Copy to, from or within a machine" in term.text, "copying with a machine comes first"
    term.type("\x1b")
    assert term.finish() == 130, term.text


@test
def asks_for_the_machine_next(sandbox):
    sandbox.machine("alpha", host="10.0.0.1")
    sandbox.machine("beta", host="10.0.0.2", port=2222)
    term = sandbox.start()
    term.answer_by_entering("What")
    term.expect("pi@10.0.0.1")
    term.expect("pi@10.0.0.2:2222")
    assert "> alpha" in term.text, "the first machine starts out highlighted"
    term.enter()
    term.expect("Direction")
    assert "Machine: alpha" in term.text, term.text
    term.stop()


@test
def arrow_keys_move_the_choice(sandbox):
    sandbox.machine("alpha", host="10.0.0.1")
    sandbox.machine("beta", host="10.0.0.2")
    term = sandbox.start()
    term.answer_by_entering("What")
    term.expect("pi@10.0.0.2")
    term.down()
    term.expect("> beta")
    term.enter()
    term.expect("Direction")
    assert "Machine: beta" in term.text, term.text
    term.down()
    term.expect("> Fetch from beta")
    term.enter()
    term.expect("From (on beta)")
    assert "Direction: Fetch from beta" in term.text, term.text
    term.stop()


@test
def a_long_list_scrolls_inside_a_short_window(sandbox):
    for name in ("alpha", "beta", "gamma"):
        sandbox.machine(name, host=f"{name}.local")
    term = sandbox.start(rows=3)  # room for the heading and two machines
    term.answer_by_entering("What")
    term.expect("pi@alpha.local")
    assert "gamma" not in term.text, term.text
    term.down()
    term.down()
    term.expect("> gamma")
    term.enter()
    term.expect("Direction")
    assert "Machine: gamma" in term.text, term.text
    term.stop()


@test
def escape_backs_out(sandbox):
    sandbox.machine()
    term = sandbox.start("pi")
    term.expect("Direction")
    term.type("\x1b")
    assert term.finish() == 130, term.text
    assert "Cancelled." in term.text


@test
def q_backs_out(sandbox):
    sandbox.machine()
    term = sandbox.start("pi")
    term.expect("Direction")
    term.type("q")
    assert term.finish() == 130, term.text


@test
def ctrl_c_quits_from_a_menu(sandbox):
    sandbox.machine()
    term = sandbox.start("pi")
    term.expect("Direction")
    term.type("\x03")
    assert term.finish() == 130, term.text


@test
def a_named_machine_skips_the_first_question(sandbox):
    sandbox.machine()
    sandbox.machine("nas", host="nas.local")
    term = sandbox.start("nas")
    term.expect("Direction")
    assert "Machine: nas" in term.text, term.text
    assert "pi.local" not in term.text, "the machine menu should have been skipped"
    term.stop()


# ------------------------------------------------------------------ copying


@copies
@test
def sends_a_folder_with_everything_in_it(sandbox):
    sandbox.machine()
    files = {"clip.mp4": "video", "notes.txt": "day 1", "raw/clip 2.mp4": "more"}
    put(sandbox.home / "drone", files)
    term = sandbox.start()
    start_sending(term, "~/drone")
    term.expect("To (a folder on pi)")
    assert "[~]" in term.text, "the place should be filled in"
    term.enter()
    term.expect("copy the whole folder")
    assert "is a folder on this computer" in term.text
    assert "> Yes" in term.text, "a folder should start out chosen"
    term.enter()
    term.expect("Run it?")
    assert scp("-r", str(sandbox.home / "drone"), "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "drone") == files


@copies
@test
def sends_a_single_file(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.enter()  # the place offered
    term.expect("copy one file")
    assert "is a file on this computer" in term.text
    assert "> No" in term.text, "a file should start out chosen"
    term.enter()
    term.expect("Run it?")
    assert scp(str(sandbox.here / "README.md"), "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "README.md").read_text() == "# hi"


@test
def a_missing_file_is_asked_about_again(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "/nowhere/at/all")
    term.expect("Nothing called /nowhere/at/all")
    term.type("README.md\r")
    term.expect("To (a folder on pi)")
    assert "[~]" in term.text, term.text
    term.stop()


@copies
@test
def names_with_spaces_in_need_no_quoting(sandbox):
    sandbox.machine()
    put(sandbox.home / "my clips", {"clip one.mp4": "video"})
    (sandbox.remote / "video files").mkdir(parents=True)
    term = sandbox.start()
    start_sending(term, "~/my clips/clip one.mp4")
    term.expect("To (a folder on pi)")
    assert "[~]" in term.text
    term.type("~/video files/clip one.mp4\r")
    term.answer_by_entering("copy one file", "Run it?")
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "video files" / "clip one.mp4").read_text() == "video"


@copies
@test
def folder_can_be_chosen_for_a_file(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)")
    term.expect("copy one file")
    term.up()  # change the answer from No to Yes, which adds -r
    term.enter()
    term.expect("Run it?")
    assert scp("-r", str(sandbox.here / "README.md"), "pi@pi.local:~") in term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "README.md").read_text() == "# hi"


@copies
@test
def fetches_a_folder_from_the_machine(sandbox):
    sandbox.machine()
    files = {"a.jpg": "a", "2024/b.jpg": "b"}
    put(sandbox.remote / "photos", files)
    term = sandbox.start()
    start_fetching(term, "~/photos")
    term.expect("To (a folder on this computer")
    assert "[.]" in term.text
    term.enter()
    term.expect("copy the whole folder")
    assert "only pi can say" in term.text
    assert "> Yes" in term.text, "the safer answer should start out chosen"
    term.enter()
    term.expect("Run it?")
    assert scp("-r", "pi@pi.local:~/photos", str(sandbox.here)) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.here / "photos") == files


@test
def fetches_a_single_file(sandbox):
    sandbox.machine()
    put(sandbox.remote / "logs", {"app.log": "line"})
    term = sandbox.start("pi", "-n")
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("From (on pi)")
    term.type("logs/app.log\r")
    term.answer_by_entering("To (a folder on this computer")
    term.expect("copy one file")
    term.down()
    term.enter()
    status = term.finish()
    assert scp("pi@pi.local:logs/app.log", str(sandbox.here)) in term.text, term.text
    assert status == 0, term.text
    assert not (sandbox.here / "app.log").exists(), "--dry-run must not copy anything"


@copies
@test
def a_destination_that_is_not_a_folder_is_asked_about_again(sandbox):
    sandbox.machine()
    put(sandbox.remote / "logs", {"app.log": "line"})
    term = sandbox.start("pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("From (on pi)")
    term.type("logs/app.log\r")
    term.expect("To (a folder on this computer")
    term.type("missing/folder\r")
    term.expect("There is no folder called")
    term.type(".\r")
    term.answer_by_entering("copy the whole folder", "Run it?")
    assert term.finish() == 0, term.text
    assert (sandbox.here / "app.log").read_text() == "line", "scp -r must work for one file too"


@copies
@test
def sending_the_same_folder_again_updates_it(sandbox):
    sandbox.machine()
    put(sandbox.home / "drone", {"clip.mp4": "new"})
    files = {"notes.txt": "left over from last time"}
    put(sandbox.remote / "drone", files)  # what the earlier copy left on the machine
    term = sandbox.start()
    start_sending(term, "~/drone")
    term.answer_by_entering("To (a folder on pi)", "copy the whole folder")
    say_yes_to_overwriting(term, "drone")
    term.answer_by_entering("Run it?")
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "drone") == files | {"clip.mp4": "new"}, term.text


@copies
@test
def fetching_the_same_folder_again_updates_it(sandbox):
    sandbox.machine()
    files = {"a.jpg": "new"}
    put(sandbox.remote / "photos", files)
    old = {"b.jpg": "left over from last time"}
    put(sandbox.here / "photos", old)  # what the earlier copy left here
    term = sandbox.start()
    start_fetching(term, "~/photos")
    term.answer_by_entering("To (a folder on this computer", "copy the whole folder")
    say_yes_to_overwriting(term, "photos")
    term.answer_by_entering("Run it?")
    assert term.finish() == 0, term.text
    assert contents(sandbox.here / "photos") == files | old, term.text
    assert not (sandbox.here / "photos" / "photos").exists(), "the folder must not be nested"


@test
def a_finished_run_leaves_a_tidy_record(sandbox):
    sandbox.machine()
    put(sandbox.home / "drone", {"clip.mp4": "video"})
    term = sandbox.start("-n")
    start_sending(term, "~/drone")
    term.answer_by_entering("To (a folder on pi)", "copy the whole folder")
    assert term.finish() == 0, term.text
    drone = str(sandbox.home / "drone")
    assert term.visible.splitlines() == [
        "",  # the line the shell's prompt was on
        "What: Copy to, from or within a machine",
        "Machine: pi",
        "Direction: Send to pi",
        "From (on this computer, Tab completes) ~/drone",
        "To (a folder on pi) [~]",
        f"({drone} is a folder on this computer)",
        "Folder: Yes",
        scp("-r", drone, "pi@pi.local:~"),
    ], term.visible


@test
def asking_not_to_run_leaves_everything_alone(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)", "copy one file")
    term.expect("Run it?")
    term.type("n")
    assert term.finish() == 0, term.text
    assert "Not run." in term.text
    assert list(sandbox.remote.iterdir()) == []


@copies
@test
def y_runs_the_command(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)", "copy one file")
    term.expect("Run it?")
    term.type("y")
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "README.md").exists()


@copies
@test
def tab_completes_paths_on_this_computer(sandbox):
    sandbox.machine()
    put(sandbox.home / "drone", {"clip.mp4": "video"})
    term = sandbox.start()
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("From (on this computer")
    term.type("~/dro\t")
    term.expect("~/drone/")
    term.enter()
    term.answer_by_entering("To (a folder on pi)", "copy the whole folder")
    term.expect("Run it?")
    assert scp("-r", str(sandbox.home / "drone"), "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "drone" / "clip.mp4").read_text() == "video"


@copies
@test
def a_port_and_a_key_are_passed_to_scp(sandbox):
    key = sandbox.home / "keys" / "id_pi"
    put(key.parent, {"id_pi": "not a real key"})
    sandbox.machine(port=2222, key="~/keys/id_pi")
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)", "copy one file")
    term.expect("Run it?")
    assert scp("-P", "2222", "-i", str(key), str(sandbox.here / "README.md"),
               "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert "-p 2222" in " ".join(sandbox.ssh_calls()), sandbox.ssh_calls()


@copies
@test
def a_default_folder_other_than_home_is_used(sandbox):
    # The far end of the copies is this computer, so the folder has to exist here too.
    folder = sandbox.remote / "srv" / "files"
    sandbox.machine(remote_dir=str(folder))
    folder.mkdir(parents=True)
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.expect("To (a folder on pi)")
    assert f"[{folder}]" in term.text, term.text
    term.enter()
    term.answer_by_entering("copy one file")
    term.expect("Run it?")
    term.enter()
    assert term.finish() == 0, term.text
    assert (folder / "README.md").read_text() == "# hi"


# ------------------------------------------------------------------ picking with yazi


@copies
@test
def sends_a_file_picked_in_yazi(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    (sandbox.remote / "inbox").mkdir()
    sandbox.picks(["README.md"], ["inbox"])
    term = sandbox.start()
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("Run it?")
    assert "copy one file" not in term.text, "a picked file needs no Folder question"
    inbox = str(sandbox.remote / "inbox")
    assert scp(str(sandbox.here / "README.md"), f"pi@pi.local:{inbox}") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "inbox" / "README.md").read_text() == "# hi"
    # yazi opens in the folder copyto was started in, then in the machine's own folder.
    assert sandbox.yazi_calls() == [str(sandbox.here), str(sandbox.remote)], sandbox.yazi_calls()


@copies
@test
def sends_a_picked_folder_with_everything_in_it(sandbox):
    sandbox.machine()
    files = {"clip.mp4": "video", "raw/clip 2.mp4": "more"}
    put(sandbox.here / "drone", files)
    sandbox.picks(["drone"], [])  # then leave yazi on the far side, to type the place
    term = sandbox.start()
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("To (a folder on pi)")
    assert "[~]" in term.text, "quitting yazi should leave the place to type"
    term.enter()
    term.expect("Run it?")
    assert "Folder: Yes" in term.text, term.text
    assert scp("-r", str(sandbox.here / "drone"), "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "drone") == files


@copies
@test
def sends_several_marked_things_at_once(sandbox):
    sandbox.machine()
    put(sandbox.here, {"notes.txt": "day 1", "clips/a.mp4": "video"})
    sandbox.picks(["notes.txt", "clips"], [])
    term = sandbox.start()
    term.answer_by_entering("What", "Machine", "Direction", "To (a folder on pi)")
    term.expect("Run it?")
    assert scp("-r", str(sandbox.here / "notes.txt"), str(sandbox.here / "clips"),
               "pi@pi.local:~") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote) == {"notes.txt": "day 1", "clips/a.mp4": "video"}


@copies
@test
def fetches_a_folder_picked_in_yazi_there(sandbox):
    sandbox.machine()
    files = {"a.jpg": "a", "2024/b.jpg": "b"}
    put(sandbox.remote / "photo album", files)
    (sandbox.here / "incoming").mkdir()
    sandbox.picks(["photo album"], ["incoming"])
    term = sandbox.start("pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("Run it?")
    assert "only pi can say" not in term.text, "the far side said it was a folder"
    album, incoming = str(sandbox.remote / "photo album"), str(sandbox.here / "incoming")
    assert scp("-r", f"pi@pi.local:{album}", incoming) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.here / "incoming" / "photo album") == files
    assert sandbox.yazi_calls() == [str(sandbox.remote), str(sandbox.here)], sandbox.yazi_calls()
    # The file yazi wrote its pick to on the far side is cleared away after.
    left = re.findall(r"/tmp/copyto-[0-9a-f]{16}", "\n".join(sandbox.ssh_calls()))
    assert left and not any(os.path.exists(path) for path in left), left


@test
def picking_a_file_for_the_place_picks_its_folder(sandbox):
    sandbox.machine()
    put(sandbox.remote / "logs", {"app.log": "line"})
    (sandbox.here / "notes.txt").write_text("x")
    sandbox.picks(["logs/app.log"], ["notes.txt"])
    term = sandbox.start("pi", "-n")
    term.expect("Direction")
    term.down()
    term.enter()
    assert term.finish() == 0, term.text
    log = str(sandbox.remote / "logs" / "app.log")
    assert scp(f"pi@pi.local:{log}", str(sandbox.here)) in term.text, term.text


@test
def marking_several_places_to_copy_to_is_refused(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    (sandbox.remote / "a").mkdir()
    (sandbox.remote / "b").mkdir()
    sandbox.picks(["README.md"], ["a", "b"])
    term = sandbox.start("-n")
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("Pick one folder to copy to")
    term.expect("To (a folder on pi)")
    term.stop()


@test
def a_picked_run_leaves_a_tidy_record(sandbox):
    sandbox.machine()
    put(sandbox.here, {"a.txt": "a", "b.txt": "b"})
    (sandbox.remote / "inbox").mkdir()
    sandbox.picks(["a.txt", "b.txt"], ["inbox"])
    term = sandbox.start("-n")
    term.answer_by_entering("What", "Machine", "Direction")
    assert term.finish() == 0, term.text
    a, b, inbox = str(sandbox.here / "a.txt"), str(sandbox.here / "b.txt"), str(sandbox.remote / "inbox")
    assert term.visible.splitlines() == [
        "",  # the line the shell's prompt was on
        "What: Copy to, from or within a machine",
        "Machine: pi",
        "Direction: Send to pi",
        f"From: {a}",
        f"      {b}",
        f"To: {inbox}",
        "Folder: No",
        scp(a, b, f"pi@pi.local:{inbox}"),
    ], term.visible


# ------------------------------------------------------------------ on this computer


def choose_what(term, label):
    """Go down the first menu to `label`, and take it."""
    term.expect("What")
    for _ in range(["Copy to, from", "Move to, from", "Copy on this", "Move on this"].index(label)):
        term.down()
    term.expect(f"> {label}")
    term.enter()


@test
def copies_a_folder_on_this_computer_with_no_machine_saved(sandbox):
    files = {"clip.mp4": "video", "raw/clip 2.mp4": "more"}
    put(sandbox.here / "drone", files)
    (sandbox.here / "backup").mkdir()
    term = sandbox.start()
    choose_what(term, "Copy on this")
    term.expect("From (on this computer")
    term.type("drone\r")
    term.expect("To (a folder on this computer")
    term.type("backup\r")
    term.expect("Run it?")
    assert "Add one now" not in term.text, "copying here needs no machine"
    assert "Folder" not in term.text, "here, copyto can see it is a folder"
    drone, backup = str(sandbox.here / "drone"), str(sandbox.here / "backup")
    assert shlex.join(["cp", "-r", drone, backup]) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.here / "backup" / "drone") == files
    assert contents(sandbox.here / "drone") == files, "a copy leaves the original alone"


@test
def moves_marked_things_on_this_computer(sandbox):
    put(sandbox.here, {"notes.txt": "day 1", "clips/a.mp4": "video"})
    (sandbox.here / "archive").mkdir()
    sandbox.picks(["notes.txt", "clips"], ["archive"])
    term = sandbox.start("mv")
    term.expect("Run it?")
    notes, clips, archive = (str(sandbox.here / name) for name in ("notes.txt", "clips", "archive"))
    assert shlex.join(["mv", notes, clips, archive]) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.here) == {"archive/notes.txt": "day 1", "archive/clips/a.mp4": "video"}


@test
def copies_one_file_on_this_computer_without_r(sandbox):
    (sandbox.here / "README.md").write_text("# hi")
    (sandbox.here / "docs").mkdir()
    sandbox.picks(["README.md"], ["docs"])
    term = sandbox.start("cp", "-n")
    assert term.finish() == 0, term.text
    readme, docs = str(sandbox.here / "README.md"), str(sandbox.here / "docs")
    assert shlex.join(["cp", readme, docs]) in term.text, term.text
    assert not (sandbox.here / "docs" / "README.md").exists(), "--dry-run must not copy anything"


@test
def moving_the_home_folder_is_refused(sandbox):
    term = sandbox.start("mv")
    term.expect("From (on this computer")
    term.type("~\r")
    assert term.finish() == 1, term.text
    assert "will not move" in term.text, term.text


@test
def cp_and_mv_take_no_machine(sandbox):
    sandbox.machine()
    status, output = sandbox.run("cp", "pi")
    assert status == 1, output
    assert "usage" in output, output


# ------------------------------------------------------------------ moving with a machine


@copies
@test
def moves_a_folder_to_a_machine(sandbox):
    sandbox.machine()
    files = {"clip.mp4": "video", "raw/clip 2.mp4": "more"}
    put(sandbox.home / "drone", files)
    term = sandbox.start()
    choose_what(term, "Move to, from")
    term.answer_by_entering("Machine", "Direction")
    term.expect("From (on this computer")
    term.type("~/drone\r")
    term.answer_by_entering("To (a folder on pi)", "copy the whole folder")
    term.expect("Run it?")
    drone = str(sandbox.home / "drone")
    assert scp("-r", drone, "pi@pi.local:~") + " && " + shlex.join(["rm", "-r", drone]) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "drone") == files
    assert not (sandbox.home / "drone").exists(), "a move takes the original away"


@copies
@test
def moves_a_file_picked_on_a_machine_to_here(sandbox):
    sandbox.machine()
    put(sandbox.remote / "logs", {"app 1.log": "line"})
    sandbox.picks(["logs/app 1.log"], [])
    term = sandbox.start("smv", "pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.answer_by_entering("To (a folder on this computer")
    term.expect("Run it?")
    log = str(sandbox.remote / "logs" / "app 1.log")
    delete = f'ssh pi@pi.local "rm -- {shlex.quote(log)}"'  # the path has spaces in
    assert scp(f"pi@pi.local:{log}", str(sandbox.here)) + " && " + delete in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.here / "app 1.log").read_text() == "line"
    assert not (sandbox.remote / "logs" / "app 1.log").exists(), "a move takes the original away"


@copies
@test
def a_typed_path_on_the_machine_is_moved_from_its_home_folder(sandbox):
    sandbox.machine()
    put(sandbox.remote / "photos", {"a.jpg": "a"})
    term = sandbox.start("smv", "pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("From (on pi)")
    term.type("~/photos\r")
    term.answer_by_entering("To (a folder on this computer", "copy the whole folder", "Run it?")
    assert term.finish() == 0, term.text
    assert contents(sandbox.here / "photos") == {"a.jpg": "a"}
    assert not (sandbox.remote / "photos").exists(), term.text


@copies
@test
def a_move_whose_copy_fails_keeps_the_original(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    term = sandbox.start("smv", "pi")
    term.answer_by_entering("Direction")
    term.expect("From (on this computer")
    term.type("README.md\r")
    term.expect("To (a folder on pi)")
    term.type("no/such/folder\r")
    term.answer_by_entering("copy one file", "Run it?")
    assert term.finish() != 0, term.text
    assert "the original was left where it was" in term.text, term.text
    assert (sandbox.here / "README.md").read_text() == "# hi"


@test
def moving_the_machines_home_folder_is_refused(sandbox):
    sandbox.machine()
    term = sandbox.start("smv", "pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.expect("From (on pi)")
    term.type("~\r")
    assert term.finish() == 1, term.text
    assert "will not move the machine's home folder" in term.text, term.text


# ------------------------------------------------------------------ within a machine


def choose_within(term):
    """Take the third answer to Direction: from one place on the machine to another."""
    term.expect("Direction")
    term.down()
    term.down()
    term.expect("> Within pi")
    term.enter()


@test
def copies_a_picked_folder_within_a_machine(sandbox):
    sandbox.machine()
    files = {"a.jpg": "a", "2024/b.jpg": "b"}
    put(sandbox.remote / "photos", files)
    (sandbox.remote / "backup").mkdir()
    sandbox.picks(["photos"], ["backup"])
    term = sandbox.start("pi")
    choose_within(term)
    term.expect("Run it?")
    photos, backup = str(sandbox.remote / "photos"), str(sandbox.remote / "backup")
    command = f"cp -r -- {shlex.quote(photos)} {shlex.quote(backup)}"
    assert f'ssh pi@pi.local "{command}"' in term.text, term.text
    assert "scp" not in term.text.split("Direction: Within pi")[1], "nothing comes to this computer"
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "backup" / "photos") == files
    assert contents(sandbox.remote / "photos") == files, "a copy leaves the original alone"


@test
def moves_typed_paths_within_a_machine(sandbox):
    sandbox.machine()
    put(sandbox.remote / "inbox", {"a.txt": "a"})
    (sandbox.remote / "archive").mkdir()
    term = sandbox.start("smv", "pi")
    choose_within(term)
    term.expect("From (on pi)")
    term.type("~/inbox/a.txt\r")
    term.expect("To (a folder on pi)")
    term.type("~/archive\r")
    term.expect("Run it?")
    assert "ssh pi@pi.local 'mv -- inbox/a.txt archive'" in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote) == {"archive/a.txt": "a"}


@test
def a_typed_path_within_a_machine_is_copied_with_r(sandbox):
    sandbox.machine()
    term = sandbox.start("scp", "pi", "-n")
    choose_within(term)
    term.expect("From (on pi)")
    term.type("notes.txt\r")
    term.expect("To (a folder on pi)")
    term.enter()  # the machine's own folder, ~
    assert term.finish() == 0, term.text
    assert "ssh pi@pi.local 'cp -r -- notes.txt .'" in term.text, term.text


@test
def moving_a_folder_holding_the_machines_home_is_refused(sandbox):
    sandbox.machine()
    sandbox.picks([".."])  # yazi opens in the home folder: this is the folder above it
    term = sandbox.start("smv", "pi")
    choose_within(term)
    assert term.finish() == 1, term.text
    assert "will not move the machine's home folder" in term.text, term.text
    assert sandbox.remote.exists()


# ------------------------------------------------------------------ what is there already


@copies
@test
def sending_over_a_file_already_there_asks_first(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# new")
    (sandbox.remote / "README.md").write_text("# old")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)", "copy one file")
    term.expect("> Cancel")  # with nothing else to copy, Cancel is the answer offered
    assert "Already there: README.md" in term.text, term.text
    assert "Run it?" not in term.text, "the question comes before the command"
    term.enter()
    assert term.finish() == 130, term.text
    assert (sandbox.remote / "README.md").read_text() == "# old"


@copies
@test
def saying_yes_writes_over_it(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# new")
    (sandbox.remote / "README.md").write_text("# old")
    term = sandbox.start()
    start_sending(term, "README.md")
    term.answer_by_entering("To (a folder on pi)", "copy one file")
    say_yes_to_overwriting(term, "README.md")
    term.answer_by_entering("Run it?")
    assert term.finish() == 0, term.text
    assert (sandbox.remote / "README.md").read_text() == "# new"


@copies
@test
def saying_no_copies_only_what_is_not_there(sandbox):
    sandbox.machine()
    put(sandbox.here, {"a.txt": "new a", "b.txt": "new b"})
    put(sandbox.remote / "inbox", {"a.txt": "old a"})
    sandbox.picks(["a.txt", "b.txt"], ["inbox"])
    term = sandbox.start()
    term.answer_by_entering("What", "Machine", "Direction")
    term.expect("leave them as they are, and copy the other one")
    term.enter()  # No, which is offered
    term.expect("Run it?")
    inbox = str(sandbox.remote / "inbox")
    assert scp(str(sandbox.here / "b.txt"), f"pi@pi.local:{inbox}") in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "inbox") == {"a.txt": "old a", "b.txt": "new b"}


@test
def a_move_keeps_the_original_of_what_it_leaves_alone(sandbox):
    put(sandbox.here, {"notes.txt": "new", "clips/a.mp4": "video", "archive/notes.txt": "old"})
    sandbox.picks(["notes.txt", "clips"], ["archive"])
    term = sandbox.start("mv")
    term.expect("Overwrite")
    term.enter()  # No
    term.expect("Run it?")
    clips, archive = str(sandbox.here / "clips"), str(sandbox.here / "archive")
    assert shlex.join(["mv", clips, archive]) in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert contents(sandbox.here) == {
        "notes.txt": "new", "archive/notes.txt": "old", "archive/clips/a.mp4": "video"
    }


@copies
@test
def fetching_over_a_file_here_asks_first(sandbox):
    sandbox.machine()
    put(sandbox.remote / "logs", {"app.log": "new"})
    (sandbox.here / "app.log").write_text("old")
    sandbox.picks(["logs/app.log"], [])
    term = sandbox.start("pi")
    term.expect("Direction")
    term.down()
    term.enter()
    term.answer_by_entering("To (a folder on this computer")
    say_yes_to_overwriting(term, "app.log")
    term.answer_by_entering("Run it?")
    assert term.finish() == 0, term.text
    assert (sandbox.here / "app.log").read_text() == "new"


@test
def copying_within_a_machine_over_a_folder_asks_first(sandbox):
    sandbox.machine()
    put(sandbox.remote / "photos", {"a.jpg": "new"})
    put(sandbox.remote / "backup" / "photos", {"a.jpg": "old", "b.jpg": "old"})
    sandbox.picks(["photos"], ["backup"])
    term = sandbox.start("pi")
    choose_within(term)
    say_yes_to_overwriting(term, "photos")
    term.answer_by_entering("Run it?")
    assert term.finish() == 0, term.text
    assert contents(sandbox.remote / "backup" / "photos") == {"a.jpg": "new", "b.jpg": "old"}


@test
def a_file_typed_as_the_folder_on_the_machine_is_asked_about_again(sandbox):
    sandbox.machine()
    (sandbox.here / "README.md").write_text("# hi")
    (sandbox.remote / "notes.txt").write_text("keep me")
    term = sandbox.start("-n")
    start_sending(term, "README.md")
    term.expect("To (a folder on pi)")
    term.type("notes.txt\r")
    term.expect("notes.txt is a file on pi, not a folder.")
    term.type("~\r")
    term.answer_by_entering("copy one file")
    assert term.finish() == 0, term.text
    assert scp(str(sandbox.here / "README.md"), "pi@pi.local:~") in term.text, term.text
    assert (sandbox.remote / "notes.txt").read_text() == "keep me"


@test
def a_skipped_run_leaves_a_tidy_record(sandbox):
    sandbox.machine()
    put(sandbox.here, {"a.txt": "a", "b.txt": "b"})
    put(sandbox.remote / "inbox", {"a.txt": "old"})
    sandbox.picks(["a.txt", "b.txt"], ["inbox"])
    term = sandbox.start("pi", "-n")
    term.answer_by_entering("Direction", "Overwrite")
    assert term.finish() == 0, term.text
    a, b, inbox = str(sandbox.here / "a.txt"), str(sandbox.here / "b.txt"), str(sandbox.remote / "inbox")
    assert term.visible.splitlines() == [
        "Machine: pi",
        "Direction: Send to pi",
        f"From: {a}",
        f"      {b}",
        f"To: {inbox}",
        "Folder: No",
        "Already there: a.txt",
        "Overwrite: No",
        scp(b, f"pi@pi.local:{inbox}"),
    ], term.visible


# ------------------------------------------------------------------ other commands


@test
def add_saves_a_machine(sandbox):
    term = sandbox.start("add")
    for question, answer in [
        ("Short name", "pi"),
        ("Host name or IP address", "raspberrypi.local"),
        ("Username", "pi"),
        ("SSH port", ""),
        ("SSH key file", "~/keys/id_pi"),
        ("Folder to copy into", ""),
    ]:
        term.expect(question)
        term.type(answer + "\r")
    term.expect("Saved pi.")
    term.expect("Test the connection")
    term.type("n")  # skip trying the connection
    term.expect("Share the list with your other machines")
    term.type("n")
    assert term.finish() == 0, term.text
    saved = json.loads(sandbox.saved.read_text())
    assert saved == {
        "machines": {
            "pi": {
                "host": "raspberrypi.local",
                "user": "pi",
                "port": 22,
                "key": "~/keys/id_pi",
                "remote_dir": "~",
            }
        }
    }, saved


@test
def add_can_try_the_connection(sandbox):
    term = sandbox.start("add")
    for question, answer in [
        ("Short name", "pi"),
        ("Host name or IP address", "pi.local"),
        ("Username", ""),
        ("SSH port", ""),
        ("SSH key file", ""),
        ("Folder to copy into", ""),
    ]:
        term.expect(question)
        term.type(answer + "\r")
    term.expect("Test the connection")
    term.enter()
    term.expect("Connected to pi.")
    term.expect("Share the list with your other machines")
    term.type("n")
    assert term.finish() == 0, term.text
    # Pressing Enter at the username keeps this computer's own user name.
    user = getpass.getuser()
    assert sandbox.ssh_calls() == [f"-p 22 -o ConnectTimeout=10 {user}@pi.local true"], sandbox.ssh_calls()


@test
def add_rejects_a_name_taken_by_a_command(sandbox):
    term = sandbox.start("add")
    term.expect("Short name")
    term.type("list\r")
    term.expect("is taken")
    term.type("smv\r")  # the names of what copyto does are taken too
    deadline = time.monotonic() + 15
    while term.text.count("is taken") < 2:
        assert time.monotonic() < deadline, f"smv was not refused. Screen:\n{term.text}"
        term._read(0.05)
    time.sleep(0.3)  # as a person would, press Ctrl-C a moment after the last key
    term.type("\x03")
    assert term.finish() == 130, term.text
    assert not sandbox.saved.exists()


@test
def list_shows_the_machines(sandbox):
    sandbox.machine()
    sandbox.machine("nas", host="nas.local", port=2222, key="~/keys/id_nas", remote_dir="/srv")
    status, output = sandbox.run("list")
    assert status == 0, output
    assert [line.split() for line in output.splitlines()] == [
        "nas pi@nas.local:2222 into /srv with ~/keys/id_nas".split(),
        "pi pi@pi.local into ~".split(),
    ], output


@test
def forget_forgets_a_machine(sandbox):
    sandbox.machine()
    sandbox.machine("nas", host="nas.local")
    status, output = sandbox.run("forget", "pi")
    assert status == 0, output
    assert "Removed pi." in output, output
    assert list(json.loads(sandbox.saved.read_text())["machines"]) == ["nas"]
    status, output = sandbox.run("forget", "pi")
    assert status == 1, output
    assert "no machine called 'pi'" in output, output


@test
def an_unknown_name_is_an_error(sandbox):
    sandbox.machine()
    status, output = sandbox.run("nope")
    assert status == 1, output
    assert "no machine called 'nope'" in output, output
    assert "Add one now" not in output, "a name that was typed should not lead to adding a machine"


@test
def an_unknown_name_is_an_error_when_nothing_is_saved_yet(sandbox):
    status, output = sandbox.run("nope")
    assert status == 1, output
    assert "no machine called 'nope'" in output, output
    assert not sandbox.saved.exists(), "nothing should have been saved"


@test
def help_prints_the_commands(sandbox):
    status, output = sandbox.run("--help")
    assert status == 0, output
    for word in ("copyto add", "copyto list", "copyto smv", "copyto cp", "copyto mv",
                 "copyto share", "--dry-run"):
        assert word in output, output


# ------------------------------------------------------------------ several machines


def answer_add_questions(term, name, host):
    for question, answer in [
        ("Short name", name),
        ("Host name or IP address", host),
        ("Username", "me"),
        ("SSH port", ""),
        ("SSH key file", ""),
        ("Folder to copy into", ""),
    ]:
        term.expect(question)
        term.type(answer + "\r")


@test
def the_machine_menu_adds_another_and_carries_on_with_it(sandbox):
    sandbox.machine()
    term = sandbox.start("-n")
    term.answer_by_entering("What")
    term.expect("Add a machine")
    term.down()
    term.expect("> Add a machine")
    term.enter()
    answer_add_questions(term, "nas", "nas.local")
    term.expect("Test the connection")
    term.type("n")
    term.expect("copyto share")  # how to put it on the other machines, without asking now
    term.expect("Direction")
    assert "Machine: nas" in term.text, term.text
    term.stop()
    assert set(json.loads(sandbox.saved.read_text())["machines"]) == {"nas", "pi"}


@test
def the_first_machine_added_is_used_straight_away(sandbox):
    term = sandbox.start("-n")
    term.answer_by_entering("What", "Add one now?")
    answer_add_questions(term, "pi", "pi.local")
    term.expect("Test the connection")
    term.type("n")
    term.expect("Direction")
    assert "Machine: pi" in term.text, term.text
    term.stop()


@test
def share_puts_the_list_and_copyto_on_every_machine(sandbox):
    sandbox.machine()
    sandbox.machine("nas", host="nas.local", user="me")
    pi, nas = sandbox.far_machine("pi.local"), sandbox.far_machine("nas.local")
    term = sandbox.start("share")
    for question, answer in [
        ("Name for this computer", "laptop"),
        ("Host name or IP address", "laptop.local"),
        ("Username", "lex"),
        ("SSH port", ""),
        ("Folder to copy into", ""),
    ]:
        term.expect(question)
        term.type(answer + "\r")
    term.expect("Install copyto on nas, pi too")
    term.enter()
    assert term.finish() == 0, term.text
    assert "The list: laptop, nas, pi" in term.text, term.text
    saved = json.loads(sandbox.saved.read_text())
    assert saved["machines"]["laptop"] == {
        "host": "laptop.local", "user": "lex", "port": 22, "key": None, "remote_dir": "~"
    }, saved
    assert (sandbox.saved.parent / "this").read_text() == "laptop\n"
    for home, name in [(pi, "pi"), (nas, "nas")]:
        assert json.loads((home / ".config/copyto/machines.json").read_text()) == saved
        assert (home / ".config/copyto/this").read_text() == f"{name}\n"
        installed = home / ".local/bin/copyto"
        assert installed.read_text() == PROGRAM.read_text(), "copyto itself goes there"
        assert os.access(installed, os.X_OK)


@test
def each_machine_leaves_itself_out(sandbox):
    sandbox.this_is("laptop", host="laptop.local")
    sandbox.machine()
    term = sandbox.start()
    term.answer_by_entering("What")
    term.expect("Add a machine")
    menu = term.text.split("Machine")[-1]
    assert "pi.local" in menu and "laptop" not in menu, term.text
    term.stop()
    status, output = sandbox.run("laptop")
    assert status == 1 and "is this computer" in output, output
    status, output = sandbox.run("list")
    assert "laptop.local   into ~   (this computer)" in output, output


@test
def share_adds_what_the_others_have_saved(sandbox):
    sandbox.this_is("laptop", host="laptop.local", user="lex")
    sandbox.machine()
    sandbox.far_machine("pi.local", this="pi", copyto=True, machines={
        "pi": {"host": "localhost", "user": "pi"},  # how pi reaches itself: left out
        "thinkpad": {"host": "laptop.local", "user": "lex"},  # this computer, by another name
        "box": {"host": "box.local", "user": "me", "port": 2222},
    })
    box = sandbox.far_machine("box.local")
    term = sandbox.start("share")
    term.expect("Install copyto on box too")
    term.type("n")
    assert term.finish() == 0, term.text
    assert "pi: has box saved, so it is added to the list" in term.text, term.text
    saved = json.loads(sandbox.saved.read_text())
    assert sorted(saved["machines"]) == ["box", "laptop", "pi"], saved
    assert saved["machines"]["pi"]["host"] == "pi.local", "this computer's entries win"
    assert json.loads((box / ".config/copyto/machines.json").read_text()) == saved
    assert not (box / ".local/bin/copyto").exists(), "asked not to install"


@test
def share_leaves_out_a_machine_it_cannot_reach(sandbox):
    sandbox.this_is("laptop")
    sandbox.machine()
    sandbox.machine("nas", host="nas.local")
    pi = sandbox.far_machine("pi.local", copyto=True)
    sandbox.cut_off("nas.local")
    status, output = sandbox.run("share")
    assert status == 0, output
    assert "nas: could not connect, so it is left out this time." in output, output
    assert set(json.loads((pi / ".config/copyto/machines.json").read_text())["machines"]) == {
        "laptop", "nas", "pi"
    }


@test
def share_leaves_a_list_it_cannot_read_alone(sandbox):
    sandbox.this_is("laptop")
    sandbox.machine()
    pi = sandbox.far_machine("pi.local", copyto=True, machines="{not json")
    status, output = sandbox.run("share")
    assert status == 1, output
    assert "pi: what copyto has saved there cannot be read" in output, output
    assert (pi / ".config/copyto/machines.json").read_text() == "{not json"


@test
def forget_can_forget_on_the_other_machines_too(sandbox):
    sandbox.this_is("laptop")
    sandbox.machine()
    sandbox.machine("nas", host="nas.local")
    everything = json.loads(sandbox.saved.read_text())["machines"]
    pi = sandbox.far_machine("pi.local", this="pi", copyto=True, machines=everything)
    nas = sandbox.far_machine("nas.local", this="nas", copyto=True, machines=everything)
    term = sandbox.start("forget", "nas")
    term.expect("Forget nas on your other machines too?")
    term.enter()
    assert term.finish() == 0, term.text
    assert "pi: has the list" in term.text, term.text
    assert set(json.loads(sandbox.saved.read_text())["machines"]) == {"laptop", "pi"}
    assert set(json.loads((pi / ".config/copyto/machines.json").read_text())["machines"]) == {
        "laptop", "pi"
    }, "pi's list must not bring nas back, nor keep it"
    assert "nas" in json.loads((nas / ".config/copyto/machines.json").read_text())["machines"]


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    check_needed_programs()
    if not SFTP_SERVER:  # the tests that copy files need it to stand in for the far machine
        runnable = [run for run in tests if not getattr(run, "copies_files", False)]
        print(f"Skipping {len(tests) - len(runnable)} tests that copy files: sftp-server is not"
              " installed (on Ubuntu: sudo apt install openssh-sftp-server)\n")
        tests = runnable

    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="copyto-test-") as folder:
                run(Sandbox(pathlib.Path(folder)))
            print(f"ok     {run.__name__}")
        except AssertionError as error:
            failed += 1
            print(f"FAILED {run.__name__}\n{error}\n")
    if show:
        print("---- screen ----")
        print(repr(LAST_SCREEN))
    print(f"{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
