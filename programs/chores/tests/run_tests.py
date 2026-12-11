#!/usr/bin/env python3
"""Try chores from end to end in a pretend terminal, with stand-ins for systemd.

    python3 programs/chores/tests/run_tests.py            run every test
    python3 programs/chores/tests/run_tests.py --show <test name>
                                                          also print the screen after

systemctl, journalctl, crontab, loginctl, ssh, sudo, notify-send and claude are
swapped for tests/fake_tool.py, which keeps what systemd would know in a file and runs
a chore's command when it is started, so the tests set up no real timers and need no
network. systemd-analyze is the real one: it only works out times.
"""

import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "chores.py"
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "tests/terminal.py").exists()) / "tests"))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

TESTS = []
FAKES = ["systemctl", "journalctl", "crontab", "loginctl", "ssh", "sudo", "notify-send", "claude"]


def test(run):
    TESTS.append(run)
    return run


class Sandbox:
    def __init__(self, folder):
        self.folder = folder
        self.home = folder / "home"
        self.bin = folder / "bin"
        self.work = self.home / "work"
        for path in (self.home, self.bin, self.work):
            path.mkdir(parents=True, exist_ok=True)
        (self.bin / "fake_tool.py").write_text((HERE / "fake_tool.py").read_text())
        (self.bin / "fake_tool.py").chmod(0o755)
        for name in FAKES:
            (self.bin / name).symlink_to(self.bin / "fake_tool.py")
        self.units = self.home / ".config/systemd/user"
        self.calls_file = folder / "calls"
        self.state_file = folder / "systemd.json"
        self.crontab = folder / "crontab"
        self.copy = folder / "copied"
        self.settings = {}

    def environment(self):
        found = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "USER": "tester",
            "TERM": "xterm-256color", "LANG": "C.UTF-8", "TZ": "UTC", "DISPLAY": ":0",
            "FAKE_CALLS": str(self.calls_file), "FAKE_SYSTEMD": str(self.state_file),
            "FAKE_CRONTAB": str(self.crontab), "FAKE_SSH_COPY": str(self.copy),
        }
        found.update(self.settings)
        return {key: value for key, value in found.items() if value is not None}

    def start(self, *args):
        return Terminal([sys.executable, str(PROGRAM), *args], self.work, self.environment())

    def run(self, *args):
        done = subprocess.run([sys.executable, str(PROGRAM), *args], cwd=self.work,
                              env=self.environment(), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def seed(self, name, run, calendars=("*-*-* 09:00:00",), when="every day at 09:00", **more):
        """Set up a chore the way `chores add` does, without the questions."""
        chore = {"name": name, "kind": "command", "run": run, "folder": str(self.work), "when": when,
                 "calendars": list(calendars), "startup": False, "once": False, "tell": "never",
                 "agent": None, "job": None, "path": None, **more}
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import chores; "
                "chore = json.loads(sys.argv[2]); chores.write_units(chore); "
                "chores.must('enable', '--now', 'chores-' + chore['name'] + '.timer')")
        subprocess.run([sys.executable, "-c", code, str(PROGRAM.parent), json.dumps(chore)],
                       env=self.environment(), check=True)

    def calls(self, name=None):
        if not self.calls_file.exists():
            return []
        found = [json.loads(line) for line in self.calls_file.read_text().splitlines()]
        return [call[1:] for call in found if name is None or call[0] == name]

    def systemd(self):
        return json.loads(self.state_file.read_text())

    def unit(self, name, ending):
        return (self.units / f"chores-{name}.{ending}").read_text()


def lines_of(term):
    return [line.strip() for line in term.visible.splitlines() if line.strip()]


# ------------------------------------------------------------------ without a terminal


@test
def help_works_without_a_terminal(sandbox):
    for args in ([], ["help"], ["--help"]):
        status, output = sandbox.run(*args)
        assert status == 0 and "chores add [command | agent | reminder]" in output, (args, output)


@test
def an_unknown_command_says_so(sandbox):
    status, output = sandbox.run("frobnicate")
    assert status == 2 and "no command called 'frobnicate'" in output, output


@test
def questions_need_a_terminal(sandbox):
    status, output = sandbox.run("add")
    assert status == 2 and "run `chores add` in a terminal" in output, output
    sandbox.seed("greet", "echo hello")
    status, output = sandbox.run("run")
    assert status == 1 and "Which chore? `chores run <chore>`" in output, output


# ------------------------------------------------------------------ setting chores up


@test
def a_command_chore_set_up_from_the_menu(sandbox):
    term = sandbox.start()
    term.expect("New chore")
    assert lines_of(term)[0] == "chores   no chores yet", lines_of(term)
    term.enter()  # Run a command or script
    term.expect("What should it run?")
    term.type("echo hello from chores\r")
    term.expect("Run it in which folder?")
    term.enter()
    term.expect("When should it run?")
    term.enter()  # Every day
    term.expect("At what time?")
    term.type("7:15, 7pm\r")
    term.expect("Tell you on the desktop?")
    term.enter()  # If it fails
    term.expect("Call it what?")
    term.type("greet\r")
    term.expect("Set up greet?")
    assert "runs echo hello from chores" in term.text, term.text
    assert "every day at 07:15 and 19:00" in term.text, term.text
    assert "tells   you if it fails" in term.text, term.text
    term.type("y")
    term.expect("greet is set up")
    term.expect("next in 30 min")  # the menu again, with greet in it
    assert any(line.lstrip("> ").startswith("greet") and "next in 30 min" in line for line in lines_of(term)), lines_of(term)
    term.type("q")
    assert term.finish() == 0, term.text
    timer = sandbox.unit("greet", "timer")
    assert "OnCalendar=*-*-* 07:15:00\nOnCalendar=*-*-* 19:00:00\nPersistent=true" in timer, timer
    service = sandbox.unit("greet", "service")
    assert 'ExecStart=/bin/sh -c "echo hello from chores"' in service, service
    assert f"WorkingDirectory={sandbox.work}" in service, service
    assert ["--user", "enable", "--now", "chores-greet.timer"] in sandbox.calls("systemctl")


@test
def a_script_runs_from_its_own_folder(sandbox):
    script = sandbox.home / "bin/backup.sh"
    script.parent.mkdir()
    script.write_text("echo backing up\n")  # not executable, no #! line: run by sh
    term = sandbox.start("add", "command")
    term.expect("What should it run?")
    term.type("~/bin/backup.sh\r")
    term.expect("Run it in which folder?")
    term.expect("[~/bin]")
    term.enter()
    term.expect("When should it run?")
    term.enter()
    term.answer_by_entering("At what time?", "Tell you on the desktop?")
    term.expect("Call it what?")
    term.expect("[backup]")
    term.enter()
    term.expect("Set up backup?")
    term.type("y")
    assert term.finish() == 0, term.text
    service = sandbox.unit("backup", "service")
    assert f"ExecStart=/bin/sh -c \"sh {script}\"" in service, service
    assert f"WorkingDirectory={script.parent}" in service, service


@test
def what_a_chore_runs_reaches_the_shell_exactly_as_typed(sandbox):
    sandbox.seed("tricky", """printf '%s|' "50% done" "$HOME" 'it'"'"'s' \\\\back; echo""")
    status, output = sandbox.run("run", "tricky")
    assert status == 0, output
    assert f"50% done|{sandbox.home}|it's|\\back|" in output, output
    assert "tricky ran ok." in output, output


@test
def a_failing_chore_says_so_and_tells_the_desktop(sandbox):
    sandbox.seed("broken", "echo oops; exit 4", tell="failed")
    status, output = sandbox.run("run", "broken")
    assert status == 1, output
    assert "oops" in output and "broken failed (status 4)." in output, output
    notes = sandbox.calls("notify-send")
    assert notes and "broken failed" in notes[0], notes
    sandbox.seed("fine", "true", tell="failed")
    sandbox.run("run", "fine")
    assert len(sandbox.calls("notify-send")) == 1, "a run that works says nothing"


@test
def an_agent_chore_gives_the_agent_its_job(sandbox):
    term = sandbox.start("add", "agent")
    term.expect("Agent: Claude Code")  # the only agent here, so it is not asked
    term.expect("What should it do?")
    term.type("Summarise what changed in this repo yesterday\r")
    term.answer_by_entering("Work in which folder?")
    term.expect("When should it run?")
    term.down()  # Weekdays
    term.enter()
    term.expect("At what time?")
    term.type("8:30\r")
    term.expect("Tell you on the desktop?")
    term.enter()  # Each time it finishes, for an agent
    term.expect("[summarise-what-changed]")
    term.enter()
    term.expect("Set up summarise-what-changed?")
    assert "runs    claude -p 'Summarise what changed in this repo yesterday'" in term.text, term.text
    assert "weekdays at 08:30" in term.text, term.text
    term.type("y")
    assert term.finish() == 0, term.text
    assert "OnCalendar=Mon..Fri *-*-* 08:30:00" in sandbox.unit("summarise-what-changed", "timer")
    status, output = sandbox.run("run", "summ")
    assert status == 0 and "claude was asked: Summarise what changed in this repo yesterday" in output, output
    assert any("summarise-what-changed finished" in call for call in sandbox.calls("notify-send"))


@test
def a_reminder_once_tomorrow(sandbox):
    term = sandbox.start("add", "reminder")
    term.expect("Remind you of what?")
    term.type("Call the bank\r")
    term.expect("When should it run?")
    term.expect("> Once")  # offered first, for a reminder
    term.enter()
    term.expect("When?")
    term.type("tomorrow 9am\r")
    term.expect("[call-the-bank]")  # no question about telling you: it is the telling
    term.enter()
    term.expect("Set up call-the-bank?")
    assert "reminds you: Call the bank" in term.text and "once, tomorrow at 09:00" in term.text, term.text
    term.type("y")
    assert term.finish() == 0, term.text
    tomorrow = datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=1)
    assert f"OnCalendar={tomorrow} 09:00:00" in sandbox.unit("call-the-bank", "timer")
    sandbox.run("run", "call-the-bank")
    assert ["-a", "chores", "-u", "critical", "--", "Call the bank"] in sandbox.calls("notify-send")


@test
def without_a_desktop_there_are_no_reminders_and_no_question_about_telling(sandbox):
    sandbox.settings["DISPLAY"] = None
    term = sandbox.start()
    term.expect("New chore")
    assert "Remind me" not in term.text, term.text
    term.enter()
    term.expect("What should it run?")
    term.type("true\r")
    term.answer_by_entering("Run it in which folder?", "When should it run?", "At what time?")
    term.answer_by_entering("Call it what?")
    term.expect("Set up true?")
    assert "Tell you" not in term.text and "tells" not in term.text, term.text
    term.type("n")
    term.expect("New chore", times=2)  # back in the menu
    term.type("q")
    assert term.finish() == 0, term.text
    assert not sandbox.units.exists(), "No sets nothing up"
    status, output = sandbox.run("add", "reminder")
    assert status == 2, output  # no terminal: asks nothing


@test
def a_time_typed_in_cron_style_is_understood(sandbox):
    term = sandbox.start("add", "command")
    term.expect("What should it run?")
    term.type("true\r")
    term.answer_by_entering("Run it in which folder?")
    term.expect("When should it run?")
    term.up()  # round to the last: Type it in
    term.enter()
    term.expect("When? (cron")
    term.type("every tuesday-ish\r")
    term.expect("systemd cannot read")
    term.type("*/15 9-17 * * 1-5\r")
    term.answer_by_entering("Tell you on the desktop?")
    term.expect("Call it what?")
    term.type("often\r")
    term.expect("Set up often?")
    assert "*/15 9-17 * * 1-5 (cron)" in term.text, term.text
    term.type("y")
    assert term.finish() == 0, term.text
    assert "OnCalendar=Mon..Fri *-*-* 09..17:00/15:00" in sandbox.unit("often", "timer")


@test
def times_are_read_the_way_they_are_said(sandbox):
    sys.path.insert(0, str(PROGRAM.parent))
    import chores
    now = datetime.datetime(2026, 12, 11, 14, 30)  # a Friday afternoon
    for typed, expected in [
        ("18:30", "2026-12-11 18:30"), ("9am", "2026-12-12 09:00"), ("tomorrow 9am", "2026-12-12 09:00"),
        ("fri 9:00", "2026-12-18 09:00"), ("friday 16:00", "2026-12-11 16:00"), ("mon", "2026-12-14 09:00"),
        ("in 20 min", "2026-12-11 14:50"), ("in 2 hours", "2026-12-11 16:30"),
        ("24/12 18:00", "2026-12-24 18:00"), ("1/1", "2027-01-01 09:00"), ("2027-03-05 7.30pm", "2027-03-05 19:30"),
        ("soonish", None), ("31/02 10:00", None), ("25:00", None),
    ]:
        found = chores.parse_moment(typed, now)
        assert (found.strftime("%Y-%m-%d %H:%M") if found else None) == expected, (typed, found)
    for cron, expected in [
        ("*/5 * * * *", "*-*-* *:00/5:00"), ("0 9 * * 1-5", "Mon..Fri *-*-* 09:00:00"),
        ("30 21 * * sun", "Sun *-*-* 21:30:00"), ("0 0 1 */3 *", "*-01/3-01 00:00:00"),
        ("15 6 * * 1,3,5", "Mon,Wed,Fri *-*-* 06:15:00"), ("0 9 * * 5-7", "Fri..Sun *-*-* 09:00:00"),
        ("@daily", "daily"), ("0 9 1 * 1", None), ("1 2 3", None),
    ]:
        assert chores.cron_to_calendar(cron) == expected, (cron, chores.cron_to_calendar(cron))
    for expression in filter(None, [chores.cron_to_calendar(c) for c in ("0 0 1 */3 *", "0 9 * * 5-7")]):
        assert chores.next_runs([expression]), expression  # systemd agrees they are times


# ------------------------------------------------------------------ living with chores


@test
def the_list_shows_chores_and_everything_else_that_runs_by_itself(sandbox):
    sandbox.seed("greet", "echo hello")
    sandbox.crontab.write_text(
        "# m h dom mon dow command\nMAILTO=\"\"\n"
        f"*/5 * * * * {sandbox.home}/bin/sync.sh > /tmp/sync.log 2>&1\n"
        "@reboot ~/start.sh\n")
    state = sandbox.systemd()
    state["others"] = [
        {"unit": "photos-backup.timer", "fragment": f"{sandbox.home}/.config/systemd/user/photos-backup.timer",
         "next_in": 600, "last_ago": 7230},
        {"unit": "apt-cache-clean.timer", "fragment": "/usr/lib/systemd/user/apt-cache-clean.timer",
         "next_in": 60, "last_ago": 60},
    ]
    sandbox.state_file.write_text(json.dumps(state))
    status, output = sandbox.run("list")
    assert status == 0, output
    lines = [line.strip() for line in output.splitlines()]
    assert any(line.startswith("greet ") and line.endswith("every day at 09:00 · next in 30 min · not run yet")
               for line in lines), lines
    assert any(line.startswith("photos-backup") and "next in 10 min · last ran 2h ago" in line
               for line in lines), lines
    assert not any("apt-cache-clean" in line for line in lines), "a timer that came with the system"
    assert any(line.startswith("~/bin/sync.sh ") and "cron */5 * * * * · next in" in line for line in lines), lines
    assert any(line.startswith("~/start.sh") and "cron @reboot · at start-up" in line for line in lines), lines


@test
def run_and_show_say_what_it_printed(sandbox):
    sandbox.seed("greet", "echo hello; echo there")
    status, output = sandbox.run("show", "greet")
    assert status == 0 and "not run yet" in output and "Nothing it printed is kept" in output, output
    sandbox.run("run", "greet")
    status, output = sandbox.run("show", "gr")  # the start of a name is enough
    assert status == 0, output
    assert "runs echo hello; echo there" in output and "every day at 09:00" in output, output
    assert "ran ok just now" in output and "What it printed today at" in output, output
    assert "  hello\n  there" in output, output
    status, output = sandbox.run("show", "nope")
    assert status == 1 and "There is no chore called nope" in output, output


@test
def pause_and_resume(sandbox):
    sandbox.seed("greet", "echo hello")
    status, output = sandbox.run("pause", "greet")
    assert status == 0 and "greet is paused" in output, output
    assert ["--user", "disable", "--now", "chores-greet.timer"] in sandbox.calls("systemctl")
    assert "paused" in sandbox.run("list")[1]
    status, output = sandbox.run("resume", "greet")
    assert status == 0 and "greet runs again: every day at 09:00" in output, output
    assert "next in" in sandbox.run("list")[1]


@test
def remove_asks_first_with_no_offered(sandbox):
    sandbox.seed("greet", "echo hello")
    stamp = sandbox.home / ".local/share/systemd/timers/stamp-chores-greet.timer"
    stamp.parent.mkdir(parents=True)
    stamp.write_text("")
    term = sandbox.start("remove", "greet")
    term.expect("Remove greet for good? (runs echo hello)")
    term.enter()
    assert term.finish() == 0, term.text
    assert (sandbox.units / "chores-greet.timer").exists(), "No was the answer offered"
    term = sandbox.start("remove", "greet")
    term.expect("Remove greet for good?")
    term.type("y")
    term.expect("greet is removed")
    assert term.finish() == 0, term.text
    assert not list(sandbox.units.glob("chores-greet.*")) and not stamp.exists()
    assert ["--user", "disable", "--now", "chores-greet.timer"] in sandbox.calls("systemctl")


@test
def change_when_a_chore_runs(sandbox):
    sandbox.seed("greet", "echo hello")
    term = sandbox.start()
    term.expect("Your chores")
    term.enter()  # greet
    term.expect("Run it now")
    for _ in range(2):
        term.down()
    term.expect("> Change it")
    term.enter()
    term.expect("Change what about greet?")
    term.enter()  # When it runs
    term.expect("When should it run?")
    for _ in range(3):
        term.down()
    term.enter()  # Every few minutes or hours
    term.expect("How often?")
    term.down()
    term.down()
    term.enter()  # Every 15 minutes
    term.expect("Change greet?")
    term.type("y")
    term.expect("greet is changed")
    term.expect("every 15 minutes ·")  # the menu again, up to date
    term.type("q")
    assert term.finish() == 0, term.text
    assert "OnCalendar=*:0/15\n" in sandbox.unit("greet", "timer")
    assert ["--user", "restart", "chores-greet.timer"] in sandbox.calls("systemctl")
    assert 'ExecStart=/bin/sh -c "echo hello"' in sandbox.unit("greet", "service"), "what it runs is kept"


@test
def escape_backs_out_of_the_menu(sandbox):
    term = sandbox.start()
    term.expect("New chore")
    term.type("\x1b")
    assert term.finish() == 0, term.text


@test
def chores_offers_to_let_chores_run_while_logged_out(sandbox):
    sandbox.settings["FAKE_LINGER"] = "no"
    term = sandbox.start("add", "command")
    term.expect("What should it run?")
    term.type("true\r")
    term.answer_by_entering("Run it in which folder?", "When should it run?", "At what time?",
                            "Tell you on the desktop?", "Call it what?")
    term.expect("Set up true?")
    term.type("y")
    term.expect("sudo loginctl enable-linger tester")
    term.expect("Run it?")
    term.type("y")
    assert term.finish() == 0, term.text
    assert ["loginctl", "enable-linger", "tester"] in sandbox.calls("sudo")


@test
def without_systemd_it_says_what_is_missing(sandbox):
    sandbox.settings["FAKE_NO_SYSTEMD"] = "1"
    term = sandbox.start("add", "command")
    term.expect("needs systemd's service manager")
    assert term.finish() == 1, term.text
    assert not sandbox.units.exists()


# ------------------------------------------------------------------ other machines


@test
def chores_on_a_machine_without_it_copies_itself_there_first(sandbox):
    saved = sandbox.home / ".config/copyto/machines.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps({"machines": {
        "server": {"host": "192.0.2.10", "user": "me", "port": 2222},
        "laptop": {"host": "192.0.2.11"},
    }}))
    (saved.parent / "this").write_text("laptop")
    term = sandbox.start()
    term.expect("Your other machines")
    assert "laptop" not in term.text, "this machine is left out"
    term.up()
    term.expect("> server")
    term.enter()
    term.expect("server has no chores yet")
    term.expect("Copy chores to server?")
    term.type("y")
    term.expect("on the machine: ")
    assert term.finish() == 0, term.text
    assert sandbox.copy.read_bytes() == PROGRAM.read_bytes()
    last = sandbox.calls("ssh")[-1]
    assert last[:4] == ["-t", "-p", "2222", "me@192.0.2.10"], last
    assert last[-1].endswith("exec chores "), last
    sandbox.settings["FAKE_SSH_HAS_CHORES"] = "1"
    status, output = sandbox.run("on", "server", "list")
    assert status == 0 and "exec chores list" in output, output
    assert sandbox.calls("ssh")[-1][:3] == ["-p", "2222", "me@192.0.2.10"], "no terminal, no -t"


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="chores-test-") as folder:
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
