#!/usr/bin/env python3
"""Try skeleton from end to end in a pretend terminal.

    python3 programs/skeleton/tests/run_tests.py            run every test
    python3 programs/skeleton/tests/run_tests.py --show <test name>
                                                            also print the screen after

Each test gets a throwaway home folder, so nothing real is read or changed. Programs
skeleton runs are swapped for stand-ins in tests/ (fake_<name>) where a test needs
them, so the tests need no network and change nothing outside the sandbox.
"""

import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "skeleton.py"
# The shared pretend terminal, in tests/ at the top of the repository.
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "tests/terminal.py").exists()) / "tests"))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

TESTS = []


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

    def environment(self):
        return {"PATH": "/usr/bin:/bin", "HOME": str(self.home), "TERM": "xterm-256color",
                "LANG": "C.UTF-8"}

    def start(self, *args):
        command = [sys.executable, str(PROGRAM), *args]
        return Terminal(command, self.here, self.environment())

    def run(self, *args):
        done = subprocess.run([sys.executable, str(PROGRAM), *args], cwd=self.here,
                              env=self.environment(), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr


@test
def the_menu_runs_what_is_picked(sandbox):
    term = sandbox.start()
    term.expect("Say hello")
    term.enter()
    assert term.finish() == 0, term.text
    assert "Hello." in term.text, term.text


@test
def count_asks_for_the_folder_when_none_is_given(sandbox):
    (sandbox.here / "a.txt").write_text("a")
    term = sandbox.start("count")
    term.expect("Which folder?")
    term.enter()
    assert term.finish() == 0, term.text
    assert "1 things in it." in term.text, term.text


@test
def help_works_without_a_terminal(sandbox):
    status, output = sandbox.run("help")
    assert status == 0 and "skeleton count" in output, output
    status, output = sandbox.run()  # no terminal: no menu, the help instead
    assert status == 0 and "skeleton hello" in output, output


@test
def escape_backs_out(sandbox):
    term = sandbox.start()
    term.expect("Say hello")
    term.type("\x1b")
    assert term.finish() == 0, term.text


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="skeleton-test-") as folder:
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
