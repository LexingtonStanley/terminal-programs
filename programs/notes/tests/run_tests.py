#!/usr/bin/env python3
"""Try notes from end to end in a pretend terminal.

    python3 programs/notes/tests/run_tests.py            run every test
    python3 programs/notes/tests/run_tests.py --show <test name>
                                                         also print the screen after

Each test gets a throwaway home folder, so nothing real is read or changed. notes
runs no other programs except the text editor, which is swapped for tests/fake_editor
where a test opens it.
"""

import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "notes.py"
# The shared pretend terminal, in tests/ at the top of the repository.
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "tests/terminal.py").exists()) / "tests"))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

TESTS = []
TODAY = date.today().isoformat()


def test(run):
    TESTS.append(run)
    return run


class Sandbox:
    def __init__(self, folder):
        self.folder = folder
        self.home = folder / "home"
        self.here = folder / "here"
        self.home.mkdir()
        self.here.mkdir()
        self.bin = folder / "bin"
        self.bin.mkdir()
        shutil.copy(HERE / "fake_editor", self.bin / "editor")
        (self.bin / "editor").chmod(0o755)

    @property
    def notes(self):
        return self.home / ".local" / "share" / "notes"

    def note_file(self, day):
        return self.notes / f"{day}.md"

    def environment(self, editor=False):
        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
        }
        if editor:
            environment["EDITOR"] = str(self.bin / "editor")
        return environment

    def start(self, *args, editor=False):
        command = [sys.executable, str(PROGRAM), *args]
        return Terminal(command, self.here, self.environment(editor))

    def run(self, *args, editor=False, input_text=None):
        settings = dict(cwd=self.here, env=self.environment(editor),
                        capture_output=True, text=True)
        if input_text is not None:
            settings["input"] = input_text
        else:
            settings["stdin"] = subprocess.DEVNULL
        done = subprocess.run([sys.executable, str(PROGRAM), *args], **settings)
        return done.returncode, done.stdout + done.stderr


def read_note_file(sandbox, day):
    return sandbox.note_file(day).read_text()


# ------------------------------------------------------------------ writing


@test
def the_menu_writes_the_note_that_is_typed(sandbox):
    term = sandbox.start()
    term.expect("Write a note")
    term.enter()
    term.expect("Note?")
    term.type("hi there\r")
    assert term.finish() == 0, term.text
    assert re.search(r"^\d\d:\d\d  hi there\n", read_note_file(sandbox, TODAY), re.MULTILINE), \
        read_note_file(sandbox, TODAY)


@test
def add_writes_a_timestamped_line(sandbox):
    status, output = sandbox.run("add", "buy milk")
    assert status == 0, output
    assert f"Noted in {TODAY}." in output, output
    assert re.search(r"^\d\d:\d\d  buy milk\n", read_note_file(sandbox, TODAY), re.MULTILINE), \
        read_note_file(sandbox, TODAY)


@test
def add_asks_for_the_note_when_none_is_given(sandbox):
    term = sandbox.start("add")
    term.expect("Note?")
    term.type("phone the dentist\r")
    assert term.finish() == 0, term.text
    assert "phone the dentist" in read_note_file(sandbox, TODAY), read_note_file(sandbox, TODAY)


@test
def add_takes_a_note_piped_in(sandbox):
    status, output = sandbox.run("add", input_text="meeting at 3\n")
    assert status == 0, output
    assert "meeting at 3" in read_note_file(sandbox, TODAY), read_note_file(sandbox, TODAY)


@test
def add_without_a_terminal_and_no_note_is_an_error(sandbox):
    status, output = sandbox.run("add")
    assert status == 2, output
    assert "needs the note" in output, output
    assert not sandbox.note_file(TODAY).exists(), "nothing should have been written"


@test
def a_second_note_goes_on_its_own_line(sandbox):
    sandbox.run("add", "one")
    sandbox.run("add", "two")
    lines = read_note_file(sandbox, TODAY).splitlines()
    assert len(lines) == 2 and lines[0].endswith("one") and lines[1].endswith("two"), lines


# ------------------------------------------------------------------ reading


@test
def today_reads_the_notes_back(sandbox):
    sandbox.run("add", "hello world")
    status, output = sandbox.run("today")
    assert status == 0, output
    assert "hello world" in output, output


@test
def today_with_no_notes_says_so(sandbox):
    status, output = sandbox.run("today")
    assert status == 0, output
    assert "No notes yet today." in output, output


@test
def day_reads_another_day(sandbox):
    sandbox.notes.mkdir(parents=True, exist_ok=True)
    sandbox.note_file("2026-12-01").write_text("10:00  old note\n")
    status, output = sandbox.run("day", "2026-12-01")
    assert status == 0, output
    assert "old note" in output, output
    status, output = sandbox.run("day", "2026-12-1")  # the same day, written short
    assert status == 0 and "old note" in output, output


@test
def day_with_no_date_offers_the_days(sandbox):
    sandbox.notes.mkdir(parents=True, exist_ok=True)
    sandbox.note_file("2026-12-01").write_text("09:00  one\n")
    sandbox.note_file("2026-12-05").write_text("09:00  five\n")
    term = sandbox.start("day")
    term.expect("Read which day?")
    term.expect("2026-12-05")
    term.enter()
    assert term.finish() == 0, term.text
    assert "five" in term.text and "one" not in term.text, term.text


@test
def day_with_an_unknown_date_is_an_error(sandbox):
    status, output = sandbox.run("day", "not-a-day")
    assert status == 1, output
    assert "No day called 'not-a-day'" in output, output


@test
def yesterday_reads_yesterdays_notes(sandbox):
    from datetime import timedelta
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    sandbox.notes.mkdir(parents=True, exist_ok=True)
    sandbox.note_file(yesterday).write_text("08:00  did the bins\n")
    status, output = sandbox.run("day", "yesterday")
    assert status == 0, output
    assert "did the bins" in output, output


# ------------------------------------------------------------------ searching


@test
def search_finds_a_word_across_days(sandbox):
    sandbox.run("add", "buy milk")
    sandbox.notes.mkdir(parents=True, exist_ok=True)
    sandbox.note_file("2026-12-01").write_text("10:00  milk gone bad\n")
    status, output = sandbox.run("search", "milk")
    assert status == 0, output
    assert "buy milk" in output and "milk gone bad" in output, output


@test
def search_that_finds_nothing_says_so(sandbox):
    status, output = sandbox.run("search", "zzzz")
    assert status == 0, output
    assert "Nothing about 'zzzz'" in output, output


@test
def search_asks_for_a_word_when_none_is_given(sandbox):
    sandbox.run("add", "renew the passport")
    term = sandbox.start("search")
    term.expect("Search for")
    term.type("passport\r")
    assert term.finish() == 0, term.text
    assert "passport" in term.text, term.text


# ------------------------------------------------------------------ listing


@test
def list_shows_the_days(sandbox):
    sandbox.run("add", "one thing")
    status, output = sandbox.run("list")
    assert status == 0, output
    assert TODAY in output and "1 note" in output, output


@test
def list_with_no_notes_says_so(sandbox):
    status, output = sandbox.run("list")
    assert status == 0, output
    assert "No notes yet." in output, output


# ------------------------------------------------------------------ editing


@test
def edit_opens_the_day_in_the_editor(sandbox):
    term = sandbox.start("edit", editor=True)
    assert term.finish() == 0, term.text
    assert "edited by fake editor" in read_note_file(sandbox, TODAY), \
        read_note_file(sandbox, TODAY)


@test
def edit_without_a_terminal_is_an_error(sandbox):
    status, output = sandbox.run("edit")
    assert status == 2, output
    assert "needs a terminal" in output, output


# ------------------------------------------------------------------ the menu and help


@test
def escape_backs_out(sandbox):
    term = sandbox.start()
    term.expect("Write a note")
    term.type("\x1b")
    assert term.finish() == 0, term.text


@test
def help_works_without_a_terminal(sandbox):
    status, output = sandbox.run("help")
    assert status == 0 and "notes add" in output and "notes day" in output, output
    status, output = sandbox.run()  # no terminal: no menu, the help instead
    assert status == 0 and "notes today" in output, output


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="notes-test-") as folder:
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
