#!/usr/bin/env python3
"""Try the menu (hub.py) from end to end, with made-up programs in a throwaway copy.

    python3 tests/run_tests.py                      run every test
    python3 tests/run_tests.py --show <test name>   also print the pretend screen after

Each test copies hub.py into a temporary folder with programs of its own, so nothing
in the real programs/ folder, the real ~/.local/bin or the real config is touched.
The last tests check the real programs/ folder is laid out as the menu expects.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

TESTS = []


def test(run):
    TESTS.append(run)
    return run


# A made-up program: it says what it was run with, and that is all.
PROGRAM = """#!/usr/bin/env python3
# terminal-programs: {name}
import sys
print("ran {name}", *sys.argv[1:])
"""


class Sandbox:
    """A throwaway copy of the menu, with its own programs, home folder and bin."""

    def __init__(self, folder):
        self.folder = folder
        self.root = folder / "terminal-programs"
        self.home = folder / "home"
        self.bin = self.home / ".local" / "bin"
        (self.root / "programs").mkdir(parents=True)
        self.home.mkdir()
        shutil.copy(ROOT / "hub.py", self.root / "hub.py")
        (self.root / "hub.py").chmod(0o755)

    def program(self, name, category="Files", summary=None, actions=None, about=None):
        """Add a made-up program; `about` replaces its program.json text outright."""
        folder = self.root / "programs" / name
        folder.mkdir()
        (folder / f"{name}.py").write_text(PROGRAM.format(name=name))
        (folder / f"{name}.py").chmod(0o755)
        if about is None:
            about = {"category": category, "summary": summary or f"the {name} program"}
            if actions is not None:
                about["actions"] = actions
            about = json.dumps(about)
        (folder / "program.json").write_text(about)
        return folder

    def environment(self, **extra):
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            **extra,
        }

    def start(self, *args, **extra):
        command = [sys.executable, str(self.root / "hub.py"), *args]
        return Terminal(command, self.folder, self.environment(**extra))

    def run(self, *args, hub=None, **extra):
        """Run the menu with no terminal and return (status, output)."""
        done = subprocess.run(
            [sys.executable, str(hub or self.root / "hub.py"), *args],
            cwd=self.folder, env=self.environment(**extra), capture_output=True, text=True,
        )
        return done.returncode, done.stdout + done.stderr

    def settings(self):
        return json.loads((self.home / ".config/terminal-programs/install.json").read_text())


# ------------------------------------------------------------------ the menu


@test
def the_menu_groups_programs_by_category(sandbox):
    sandbox.program("copyto", "Files", "copy things")
    sandbox.program("tune", "Terminal audio", "play music")
    sandbox.program("tidy", "Files", "tidy things")
    term = sandbox.start()
    term.expect("Update")
    lines = [line.strip() for line in term.visible.splitlines() if line.strip()]
    assert lines[1:] == [
        "Files",
        "> copyto   copy things",
        "tidy     tidy things",
        "Terminal audio",
        "tune     play music",
        "Update   get the newest programs",
    ], term.visible
    term.type("q")
    assert term.finish() == 0, term.text


@test
def typing_narrows_the_menu_down(sandbox):
    sandbox.program("copyto", "Files", "copy things")
    sandbox.program("tune", "Terminal audio", "play music")
    term = sandbox.start()
    term.expect("Update")
    term.type("mus")
    term.expect("mus_")
    lines = [line.strip() for line in term.visible.splitlines() if line.strip()]
    assert lines[1:] == ["Terminal audio", "> tune     play music"], term.visible
    term.enter()
    assert term.finish() == 0, term.text
    assert "ran tune" in term.text, term.text


@test
def escape_clears_what_was_typed_before_leaving(sandbox):
    sandbox.program("copyto")
    term = sandbox.start()
    term.expect("Update")
    term.type("zz")
    term.expect("nothing matches")
    term.type("\x1b")
    term.expect("type to narrow it down", times=2)
    term.type("\x1b\x1b")  # pressed twice quickly: the second leaves
    assert term.finish() == 0, term.text


@test
def a_program_offers_its_commands_and_runs_the_one_picked(sandbox):
    sandbox.program("copyto", actions=[
        {"label": "Copy or move", "args": []},
        {"label": "Share the machines", "args": ["share"]},
    ])
    term = sandbox.start()
    term.expect("Update")
    term.enter()
    term.expect("copyto share")  # each command is shown as you would type it
    term.down()
    term.expect("> Share the machines")
    term.enter()
    assert term.finish() == 0, term.text
    assert "ran copyto share" in term.text, term.text


@test
def escape_goes_back_from_a_programs_commands(sandbox):
    sandbox.program("copyto", actions=[{"label": "One", "args": ["1"]}, {"label": "Two", "args": ["2"]}])
    term = sandbox.start()
    term.expect("Update")
    term.enter()
    term.expect("> One")
    term.type("\x1b")
    term.expect("type to narrow it down", times=2)  # the programs again
    term.type("q")
    assert term.finish() == 0, term.text
    assert "ran copyto" not in term.text


@test
def a_program_with_one_command_runs_straight_away(sandbox):
    sandbox.program("clock")
    term = sandbox.start()
    term.expect("Update")
    term.enter()
    assert term.finish() == 0, term.text
    assert "ran clock" in term.text, term.text


@test
def a_program_runs_by_name_through_the_menu(sandbox):
    sandbox.program("copyto")
    status, output = sandbox.run("copyto", "forget", "pi")
    assert (status, output.strip()) == (0, "ran copyto forget pi"), output
    status, output = sandbox.run("nope")
    assert status == 1 and "no program called 'nope'" in output, output


@test
def list_shows_every_program_and_its_commands(sandbox):
    sandbox.program("copyto", "Files", "copy things", [
        {"label": "Copy or move", "args": []}, {"label": "Share", "args": ["share"]}])
    sandbox.program("tune", "Terminal audio", "play music")
    status, output = sandbox.run("list")
    assert status == 0, output
    assert [line.split() for line in output.splitlines() if line.strip()] == [
        ["Files"],
        ["copyto", "copy", "things"],
        ["copyto", "Copy", "or", "move"],
        ["copyto", "share", "Share"],
        ["Terminal", "audio"],
        ["tune", "play", "music"],
    ], output


@test
def a_broken_program_json_is_left_out_and_said_so(sandbox):
    sandbox.program("copyto")
    sandbox.program("broken", about="{not json")
    status, output = sandbox.run("list")
    assert status == 0, output
    assert "broken: its program.json cannot be read" in output, output
    assert "copyto" in output, output


@test
def help_uses_the_menus_own_name(sandbox):
    sandbox.program("copyto")
    status, output = sandbox.run("install", "--name", "lex")
    assert status == 0, output
    status, output = sandbox.run("help", hub=sandbox.bin / "lex")
    assert status == 0, output
    assert "lex update" in output and "lex list" in output, output


# ------------------------------------------------------------------ installing


@test
def install_links_the_menu_and_every_program(sandbox):
    sandbox.program("copyto")
    sandbox.program("tune")
    status, output = sandbox.run("install", "--name", "lex")
    assert status == 0, output
    for name, target in [("lex", "hub.py"), ("copyto", "programs/copyto/copyto.py"),
                         ("tune", "programs/tune/tune.py")]:
        link = sandbox.bin / name
        assert link.is_symlink() and link.resolve() == (sandbox.root / target).resolve(), name
    assert sandbox.settings() == {"name": "lex", "bin": str(sandbox.bin), "root": str(sandbox.root)}
    status, output = sandbox.run(hub=sandbox.bin / "lex")  # no terminal: it lists instead
    assert "copyto" in output, output
    done = subprocess.run([str(sandbox.bin / "copyto"), "x"], capture_output=True, text=True,
                          env=sandbox.environment())
    assert done.stdout.strip() == "ran copyto x", done


@test
def install_asks_for_the_name_on_the_terminal(sandbox):
    sandbox.program("copyto")
    term = sandbox.start("install")
    term.expect("What do you want to type to open the menu? [tp]")
    term.type("ls\r")  # already a command
    term.expect("ls already runs")
    term.type("copyto\r")  # one of the programs
    term.expect("is one of the programs")
    term.type("lex\r")
    term.expect("Type lex to open the menu")
    assert term.finish() == 0, term.text
    assert (sandbox.bin / "lex").is_symlink()


@test
def install_leaves_someone_elses_command_alone(sandbox):
    sandbox.program("copyto")
    sandbox.program("tune")
    sandbox.bin.mkdir(parents=True)
    (sandbox.bin / "tune").write_text("#!/bin/sh\necho not ours\n")
    (sandbox.bin / "copyto").write_text(PROGRAM.format(name="copyto"))  # a standalone copy
    status, output = sandbox.run("install", "--name", "lex")
    assert status == 0, output
    assert "tune         left alone" in output, output
    assert (sandbox.bin / "tune").read_text() == "#!/bin/sh\necho not ours\n"
    assert (sandbox.bin / "copyto").is_symlink(), "a marked copy of the same program is replaced"
    status, output = sandbox.run("install", "--name", "lex", "--force")
    assert status == 0, output
    assert (sandbox.bin / "tune").is_symlink(), "--force replaces it"


@test
def install_replaces_a_broken_link(sandbox):
    sandbox.program("copyto")
    sandbox.bin.mkdir(parents=True)
    (sandbox.bin / "copyto").symlink_to(sandbox.folder / "gone" / "copyto.py")
    status, output = sandbox.run("install", "--name", "lex")
    assert status == 0, output
    assert (sandbox.bin / "copyto").resolve() == (sandbox.root / "programs/copyto/copyto.py").resolve()


@test
def name_gives_the_menu_another_name(sandbox):
    sandbox.program("copyto")
    sandbox.run("install", "--name", "lex")
    status, output = sandbox.run("name", "box", hub=sandbox.bin / "lex")
    assert status == 0, output
    assert (sandbox.bin / "box").is_symlink(), output
    assert not (sandbox.bin / "lex").exists(), "the old name goes"
    assert sandbox.settings()["name"] == "box"


@test
def update_pulls_a_clone_and_links_new_programs(sandbox):
    sandbox.program("copyto")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
    subprocess.run(git + ["init", "-q", str(sandbox.root)], check=True)
    subprocess.run(git + ["-C", str(sandbox.root), "add", "-A"], check=True)
    subprocess.run(git + ["-C", str(sandbox.root), "commit", "-qm", "one"], check=True)
    clone = sandbox.folder / "clone"
    subprocess.run(["git", "clone", "-q", str(sandbox.root), str(clone)], check=True)
    sandbox.run("install", "--name", "lex", hub=clone / "hub.py")
    sandbox.program("tune")  # a new program arrives upstream
    subprocess.run(git + ["-C", str(sandbox.root), "add", "-A"], check=True)
    subprocess.run(git + ["-C", str(sandbox.root), "commit", "-qm", "two"], check=True)
    status, output = sandbox.run("update", hub=sandbox.bin / "lex")
    assert status == 0, output
    assert (sandbox.bin / "tune").resolve() == (clone / "programs/tune/tune.py").resolve(), output


@test
def update_downloads_into_a_copy_without_git(sandbox):
    sandbox.program("copyto")
    installed = sandbox.folder / "installed"
    shutil.copytree(sandbox.root, installed)
    sandbox.run("install", "--name", "lex", hub=installed / "hub.py")
    sandbox.program("tune")  # the newer version, as a download
    archive = sandbox.folder / "main.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(sandbox.root, arcname="terminal-programs-main")
    status, output = sandbox.run("update", hub=sandbox.bin / "lex", TP_SOURCE=archive.as_uri())
    assert status == 0, output
    assert (installed / "programs/tune/tune.py").exists(), output
    assert (sandbox.bin / "tune").resolve() == (installed / "programs/tune/tune.py").resolve()
    assert not [p for p in sandbox.folder.iterdir() if p.name.startswith(".tp-update")]


@test
def a_download_that_is_not_the_programs_changes_nothing(sandbox):
    sandbox.program("copyto")
    installed = sandbox.folder / "installed"
    shutil.copytree(sandbox.root, installed)
    archive = sandbox.folder / "main.tar.gz"
    other = sandbox.folder / "other"
    other.mkdir()
    (other / "README").write_text("something else")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(other, arcname="something-else")
    status, output = sandbox.run("update", hub=installed / "hub.py", TP_SOURCE=archive.as_uri())
    assert status == 1 and "does not look like terminal-programs" in output, output
    assert (installed / "programs/copyto/copyto.py").exists()


# ------------------------------------------------------------------ the real programs


@test
def every_real_program_is_laid_out_as_the_menu_expects(_):
    names = []
    for folder in sorted((ROOT / "programs").iterdir()):
        if folder.name.startswith((".", "_")) or not folder.is_dir():
            continue
        about = json.loads((folder / "program.json").read_text())
        names.append(folder.name)
        assert isinstance(about["category"], str) and about["category"], folder.name
        assert isinstance(about["summary"], str) and len(about["summary"]) <= 70, folder.name
        program = folder / about.get("file", f"{folder.name}.py")
        assert program.exists() and os.access(program, os.X_OK), f"{program} must be executable"
        head = program.read_text()[:2000]
        assert f"# terminal-programs: {folder.name}" in head, f"{program} needs its marker line"
        for action in about.get("actions", []):
            assert set(action) <= {"label", "args"}, (folder.name, action)
            assert isinstance(action["label"], str) and isinstance(action.get("args", []), list)
        assert (folder / "README.md").exists(), f"{folder.name} needs a README.md"
        assert (folder / "tests" / "run_tests.py").exists(), f"{folder.name} needs tests/run_tests.py"
    assert "copyto" in names, names


@test
def every_real_program_answers_help(_):
    for folder in sorted((ROOT / "programs").iterdir()):
        if folder.name.startswith((".", "_")) or not folder.is_dir():
            continue
        about = json.loads((folder / "program.json").read_text())
        program = folder / about.get("file", f"{folder.name}.py")
        done = subprocess.run([str(program), "--help"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=20)
        assert done.returncode == 0 and done.stdout.strip(), (folder.name, done)


# Run by each program's own choose(), in a pretend terminal: a menu whose lines are all
# too long for it, to be moved about in and picked from.
NARROW = """
import importlib.util, inspect, sys
spec = importlib.util.spec_from_file_location("program", sys.argv[1])
program = importlib.util.module_from_spec(spec)
spec.loader.exec_module(program)
note = "a note long enough to run well past the right-hand edge of a narrow window"
labels = [f"Option {n} with quite a long label" for n in range(4)]
if "sections" in inspect.signature(program.choose).parameters:
    picked = program.choose("Pick one " * 8, [("Options", [(label, note, n) for n, label in enumerate(labels)])])
else:
    picked = program.choose("Pick one " * 8, [(label, note) for label in labels])
print("picked", picked)
"""


@test
def every_menu_stays_in_place_in_a_narrow_window(_):
    """A menu line wider than the window used to wrap onto a second row, so each redraw
    began a row too low: the first lines repeated, and the highlight on screen could be
    on a different option from the one Enter would pick."""
    programs = [ROOT / "hub.py", ROOT / "template/skeleton.py"]
    for folder in sorted((ROOT / "programs").iterdir()):
        if folder.is_dir() and not folder.name.startswith((".", "_")):
            programs.append(folder / f"{folder.name}.py")
    for program in programs:
        term = Terminal([sys.executable, "-c", NARROW, str(program)], ROOT,
                        {"PATH": "/usr/bin:/bin", "HOME": str(ROOT), "TERM": "xterm-256color",
                         "LANG": "C.UTF-8"}, rows=20, columns=40)
        try:
            term.expect("Option 3")
            for key in (term.down, term.down, term.down, term.up):
                key()
            term.enter()
            term.expect("picked 2")
            lines = term.visible.splitlines()
            assert sum(line.startswith("Pick one") for line in lines) <= 1, (program.name, lines)
            assert all(len(line) <= 40 for line in lines), (program.name, lines)
            assert term.finish() == 0, (program.name, term.text)
        finally:
            if not term.closed:
                term.stop()


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="hub-test-") as folder:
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
