#!/usr/bin/env python3
"""Try room from end to end in a pretend terminal, with system commands swapped out.

    python3 programs/room/tests/run_tests.py
    python3 programs/room/tests/run_tests.py --show <part of a test name>

Each test gets a throwaway home and working folder. df, du and rm are stand-ins: they
read or change only that sandbox, record their calls, and never use the network.
"""

import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "room.py"
sys.path.insert(0, str(HERE.parents[2] / "tests"))  # the shared pretend terminal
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
        self.bin = folder / "bin"
        self.empty_bin = folder / "empty-bin"
        self.calls_file = folder / "calls.jsonl"
        self.mounts = folder / "mounts"
        self.mounts.write_text(
            "/dev/test / ext4 rw,relatime 0 0\n"
            "app.AppImage /tmp/.mount_app\\040one fuse.app ro,nosuid,nodev 0 0\n"
        )
        for directory in (self.home, self.here, self.bin, self.empty_bin):
            directory.mkdir()
        for program in ("df", "du", "rm"):
            shutil.copy(HERE / f"fake_{program}", self.bin / program)
            (self.bin / program).chmod(0o755)

    def environment(self, **extra):
        environment = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            "ROOM_TEST_CALLS": str(self.calls_file),
            "ROOM_TEST_ROOT": str(self.folder),
            "ROOM_MOUNTS": str(self.mounts),
        }
        environment.update(extra)
        return environment

    def start(self, *args, **extra):
        command = [sys.executable, str(PROGRAM), *args]
        return Terminal(command, self.here, self.environment(**extra))

    def run(self, *args, **extra):
        done = subprocess.run(
            [sys.executable, str(PROGRAM), *args],
            cwd=self.here,
            env=self.environment(**extra),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        return done.returncode, done.stdout + done.stderr

    def put(self, folder, name, size):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def calls(self, program=None):
        if not self.calls_file.exists():
            return []
        calls = [json.loads(line) for line in self.calls_file.read_text().splitlines()]
        return [call for call in calls if program is None or call[0] == program]


# ------------------------------------------------------------------ menus and help


@test
def the_menu_runs_the_disk_command_that_is_picked(sandbox):
    term = sandbox.start()
    for label, command in [
        ("See free disk space", "room disks"),
        ("Find what is using space", "room scan"),
        ("Delete something to make room", "room clean"),
        ("Help", "room help"),
    ]:
        term.expect(label)
        assert command in term.text, term.text
    term.enter()
    assert term.finish() == 0, term.text
    assert "/dev/test" in term.text and "60G" in term.text, term.text
    assert ".mount_app" not in term.text, "a read-only mount has no room to make"
    assert sandbox.calls("df") == [[
        "df", "-h", "-P", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "efivarfs"
    ]], sandbox.calls()


@test
def the_menu_can_start_a_scan_which_offers_home(sandbox):
    big = sandbox.put(sandbox.home, "large.bin", 30)
    term = sandbox.start()
    term.expect("Find what is using space")
    term.down()
    term.expect("> Find what is using space")
    term.enter()
    term.expect("Which folder? [~]")
    term.enter()
    term.expect("> large.bin")
    term.enter()  # a file: show its full path and size
    assert term.finish() == 0, term.text
    assert f"File: {big}" in term.text, term.text
    assert "Size: 30 B" in term.text, term.text


@test
def escape_and_q_back_out(sandbox):
    term = sandbox.start()
    term.expect("See free disk space")
    term.type("\x1b")
    assert term.finish() == 0, term.text

    sandbox.put(sandbox.here, "a.txt", 1)
    term = sandbox.start("scan", str(sandbox.here))
    term.expect("> a.txt")
    term.type("q")
    assert term.finish() == 0, term.text
    assert not sandbox.calls("rm")


@test
def ctrl_c_quits_with_status_130(sandbox):
    term = sandbox.start()
    term.expect("See free disk space")
    term.type("\x03")
    assert term.finish() == 130, term.text


@test
def help_works_without_a_terminal(sandbox):
    for args in (("help",), ("--help",), ()):
        status, output = sandbox.run(*args)
        assert status == 0, output
        for command in ("room disks", "room scan", "room clean", "room help"):
            assert command in output, output


@test
def an_unknown_command_or_too_many_arguments_says_where_to_get_help(sandbox):
    status, output = sandbox.run("nope")
    assert status == 2 and "room help" in output, output
    status, output = sandbox.run("scan", "one", "two")
    assert status == 2 and "usage: room scan [folder]" in output, output


# ------------------------------------------------------------------ scanning


@test
def a_scan_without_a_terminal_lists_the_largest_things_first(sandbox):
    sandbox.put(sandbox.here, "small.txt", 5)
    sandbox.put(sandbox.here, "big folder/large.bin", 30)
    sandbox.put(sandbox.here, "big folder/tiny.txt", 1)
    status, output = sandbox.run("scan", str(sandbox.here))
    assert status == 0, output
    assert "36 B in " in output, output
    assert output.index("big folder/") < output.index("small.txt"), output
    assert "31 B" in output and "5 B" in output and "Free on this disk:" in output, output
    assert sandbox.calls("du") == [[
        "du", "-x", "-B1", "-a", "-d1", "-0", "--", str(sandbox.here)
    ]], sandbox.calls()


@test
def an_interactive_scan_opens_folders_and_names_a_file(sandbox):
    large = sandbox.put(sandbox.here, "big folder/large.bin", 30)
    sandbox.put(sandbox.here, "small.txt", 5)
    term = sandbox.start("scan", str(sandbox.here))
    term.expect("> big folder/")
    term.enter()
    term.expect("> large.bin")
    term.enter()
    assert term.finish() == 0, term.text
    assert f"File: {large}" in term.text, term.text
    assert "Size: 30 B" in term.text, term.text
    assert f"room clean {shlex.quote(str(large.parent))}" in term.text, term.text


@test
def a_scan_says_it_is_measuring_while_du_works(sandbox):
    sandbox.put(sandbox.here, "small.txt", 5)
    term = sandbox.start("scan", str(sandbox.here))
    term.expect("> small.txt")
    assert f"Measuring {sandbox.here}" in term.text, term.text
    assert "Measuring" not in term.visible, term.visible  # rubbed out once du answers
    term.type("q")
    assert term.finish() == 0, term.text


@test
def up_one_folder_returns_to_the_parent(sandbox):
    sandbox.put(sandbox.here, "big folder/large.bin", 30)
    term = sandbox.start("scan", str(sandbox.here))
    term.answer_by_entering("> big folder/")
    term.expect("Up one folder")
    term.down()
    term.expect("> Up one folder")
    term.enter()
    term.expect("> big folder/", times=2)
    term.down()  # big folder, then Done
    term.expect("> Done")
    term.enter()
    assert term.finish() == 0, term.text


@test
def a_missing_folder_or_a_file_is_a_helpful_error(sandbox):
    missing = sandbox.here / "missing"
    status, output = sandbox.run("scan", str(missing))
    assert status == 1 and "There is no folder called" in output, output
    assert "Choose an existing folder" in output, output
    file = sandbox.put(sandbox.here, "a.txt", 1)
    status, output = sandbox.run("scan", str(file))
    assert status == 1 and "is not a folder" in output, output


@test
def scan_without_a_terminal_needs_a_folder(sandbox):
    status, output = sandbox.run("scan")
    assert status == 2, output
    assert "needs a folder" in output and "room scan ~" in output, output
    assert not sandbox.calls("du")


@test
def a_failed_scan_says_how_to_fix_it(sandbox):
    status, output = sandbox.run(
        "scan", str(sandbox.here), ROOM_TEST_DU_FAIL=str(sandbox.here)
    )
    assert status == 1, output
    assert "could not measure" in output and "permissions" in output, output
    assert "try a folder you own" in output, output


@test
def a_partly_unreadable_scan_keeps_what_it_found_and_warns(sandbox):
    sandbox.put(sandbox.here, "a.txt", 1)
    status, output = sandbox.run(
        "scan", str(sandbox.here), ROOM_TEST_DU_PARTIAL=str(sandbox.here)
    )
    assert status == 0, output
    assert "a.txt" in output, output
    assert "sizes may be too small" in output and "permissions" in output, output


@test
def a_missing_system_program_says_how_to_install_it(sandbox):
    status, output = sandbox.run("disks", PATH=str(sandbox.empty_bin))
    assert status == 1, output
    assert "df is not installed" in output, output
    assert "sudo apt install coreutils" in output, output
    status, output = sandbox.run("scan", str(sandbox.here), PATH=str(sandbox.empty_bin))
    assert status == 1 and "du is not installed" in output, output


@test
def a_df_failure_has_a_next_step(sandbox):
    status, output = sandbox.run("disks", ROOM_TEST_DF_FAIL="1")
    assert status == 1, output
    assert "could not read disk space" in output and "df -h" in output, output


# ------------------------------------------------------------------ making room


@test
def refusing_to_delete_is_the_answer_offered_and_runs_nothing(sandbox):
    file = sandbox.put(sandbox.here, "old.txt", 20)
    term = sandbox.start("clean", str(sandbox.here))
    term.answer_by_entering("> old.txt")
    term.expect("This cannot be undone.")
    command = shlex.join(["rm", "--", str(file)])
    assert command in term.text, term.text
    assert term.text.index(command) < term.text.index("This cannot be undone."), term.text
    term.expect("No")  # wait for both answers to be drawn
    assert "> No" in term.text, "No must be the answer offered"
    term.enter()
    assert term.finish() == 0, term.text
    assert "Not deleted." in term.text, term.text
    assert file.exists() and not sandbox.calls("rm")


@test
def saying_yes_deletes_a_file_with_the_command_that_was_shown(sandbox):
    file = sandbox.put(sandbox.here, "old.txt", 20)
    term = sandbox.start("clean", str(sandbox.here))
    term.answer_by_entering("> old.txt")
    term.expect("This cannot be undone.")
    term.type("y")
    assert term.finish() == 0, term.text
    assert f"Deleted {file}." in term.text, term.text
    assert not file.exists()
    assert sandbox.calls("rm") == [["rm", "--", str(file)]], sandbox.calls()


@test
def a_folder_offers_looking_inside_before_deleting_it(sandbox):
    folder = sandbox.here / "old things"
    sandbox.put(folder, "old.bin", 20)
    term = sandbox.start("clean", str(sandbox.here))
    term.answer_by_entering("> old things/")
    term.expect("> Look inside")
    term.enter()
    term.expect("> old.bin")
    term.type("q")
    assert term.finish() == 0, term.text
    assert folder.exists() and not sandbox.calls("rm")


@test
def deleting_a_whole_folder_shows_rm_r_and_still_offers_no(sandbox):
    folder = sandbox.here / "old things"
    sandbox.put(folder, "old.bin", 20)
    term = sandbox.start("clean", str(sandbox.here))
    term.answer_by_entering("> old things/")
    term.expect("Look inside")
    term.down()
    term.expect("> Delete whole folder")
    term.enter()
    term.expect("This cannot be undone.")
    assert shlex.join(["rm", "-r", "--one-file-system", "--", str(folder)]) in term.text, term.text
    term.expect("No")
    assert "> No" in term.text, term.text
    term.type("y")
    assert term.finish() == 0, term.text
    assert not folder.exists()
    assert sandbox.calls("rm") == [["rm", "-r", "--one-file-system", "--", str(folder)]], sandbox.calls()


@test
def back_from_a_folder_question_chooses_something_else(sandbox):
    folder = sandbox.here / "old things"
    file = sandbox.put(folder, "old.bin", 20)
    term = sandbox.start("clean", str(sandbox.here))
    term.answer_by_entering("> old things/")
    term.expect("Back")
    term.down()
    term.down()
    term.expect("> Back")
    term.enter()
    term.expect("> old things/", times=2)
    term.type("q")
    assert term.finish() == 0, term.text
    assert file.exists() and not sandbox.calls("rm")


@test
def home_and_folders_holding_it_are_protected(sandbox):
    sandbox.put(sandbox.home, "keep.txt", 20000)  # larger than the folder of stand-ins
    term = sandbox.start("clean", str(sandbox.folder))
    term.answer_by_entering("> home/")
    term.expect("Delete whole folder")
    term.down()
    term.enter()
    assert term.finish() == 1, term.text
    assert "will not delete" in term.text and "Pick something inside" in term.text, term.text
    assert sandbox.home.exists() and not sandbox.calls("rm")


@test
def clean_without_a_terminal_refuses_before_reading_or_deleting(sandbox):
    file = sandbox.put(sandbox.here, "keep.txt", 20)
    status, output = sandbox.run("clean", str(sandbox.here))
    assert status == 2, output
    assert "needs a terminal" in output and "room scan FOLDER" in output, output
    status, output = sandbox.run("clean")
    assert status == 2 and "needs a terminal" in output, output
    assert file.exists() and not sandbox.calls()


@test
def an_rm_failure_leaves_the_file_and_says_what_to_check(sandbox):
    file = sandbox.put(sandbox.here, "keep.txt", 20)
    term = sandbox.start("clean", str(sandbox.here), ROOM_TEST_RM_FAIL="1")
    term.expect("> keep.txt")
    term.enter()
    term.expect("This cannot be undone.")
    term.type("y")
    assert term.finish() == 1, term.text
    assert "could not delete" in term.text and "permissions" in term.text, term.text
    assert file.exists()


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="room-test-") as folder:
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
