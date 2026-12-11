#!/usr/bin/env python3
"""Try tune from end to end in a pretend terminal, with a stand-in for cliamp.

    python3 programs/tune/tests/run_tests.py            run every test
    python3 programs/tune/tests/run_tests.py --show <test name>
                                                        also print the screen after

cliamp is swapped for tests/fake_cliamp, which answers from a state file each test
writes and plays nothing, so the tests need no music, no network and no account.
"""

import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROGRAM = HERE.parent / "tune.py"
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "tests/terminal.py").exists()) / "tests"))
import terminal  # noqa: E402
from terminal import Terminal  # noqa: E402

TESTS = []


def test(run):
    TESTS.append(run)
    return run


PLAYING = {"state": "playing", "volume": 0,
           "track": {"title": "Intro", "artist": "Nightfall", "album": "Late Hours"}}
PLEX_LISTS = [
    {"id": "pl:1", "name": "Road trip", "section": "Playlists", "track_count": 12},
    {"id": "pl:2", "name": "Late night", "section": "Playlists", "track_count": 30},
    {"id": "16168", "name": "Nightfall — Late Hours (2001)", "section": "Albums"},
]


class Sandbox:
    def __init__(self, folder):
        self.folder = folder
        self.home = folder / "home"
        self.config = folder / "cliamp"
        self.bin = folder / "bin"
        for path in (self.home, self.config, self.bin):
            path.mkdir()
        shutil.copy(HERE / "fake_cliamp", self.bin / "cliamp")
        (self.bin / "cliamp").chmod(0o755)
        self.state_file = folder / "state.json"
        self.log = folder / "calls"
        self.state(running=False)

    def state(self, running, providers=("cliamp", "radio", "local", "podcast", "plex"),
              status=None, lists=None):
        self.state_file.write_text(json.dumps({
            "running": running, "providers": list(providers),
            "status": status or dict(PLAYING),
            "lists": lists if lists is not None else {"plex": PLEX_LISTS},
        }))

    def read_state(self):
        return json.loads(self.state_file.read_text())

    def config_toml(self, text):
        (self.config / "config.toml").write_text(text)

    def environment(self, with_cliamp=True):
        return {
            "PATH": (f"{self.bin}:" if with_cliamp else "") + "/usr/bin:/bin",
            "HOME": str(self.home), "TERM": "xterm-256color", "LANG": "C.UTF-8",
            "CLIAMP_CONFIG_DIR": str(self.config),
            "FAKE_CLIAMP_STATE": str(self.state_file), "FAKE_CLIAMP_LOG": str(self.log),
        }

    def start(self, *args, with_cliamp=True):
        command = [sys.executable, str(PROGRAM), *args]
        return Terminal(command, self.folder, self.environment(with_cliamp))

    def run(self, *args, with_cliamp=True):
        done = subprocess.run([sys.executable, str(PROGRAM), *args], cwd=self.folder,
                              env=self.environment(with_cliamp), capture_output=True,
                              text=True, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def remote_calls(self, operation):
        found = []
        for call in self.calls():
            if call[:3] == ["remote", "call", operation]:
                found.append(json.loads(call[call.index("--params") + 1]))
        return found

    def stop_background(self):
        """Make sure a background stand-in started by a test does not outlive it."""
        try:
            os.kill(int((self.config / "cliamp.sock.pid").read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass


def menu_lines(term):
    return [line.strip() for line in term.visible.splitlines() if line.strip()]


# ------------------------------------------------------------------ the menu


@test
def the_menu_offers_what_the_config_sets_up(sandbox):
    sandbox.config_toml(
        '[plex]\nurl = "https://plex.example"\ntoken = "secret-token"\n'
        '[soundcloud]\n'                      # no enabled = true: stays off
        '[mixcloud]\nenabled = true\n'
        '[tidal]\n'                           # the header alone turns Tidal on
        '[spotify]\nenabled = false\n'
    )
    term = sandbox.start()
    term.expect("Settings")
    lines = menu_lines(term)
    assert lines[0] == "tune   cliamp is not running", lines
    names = [line.lstrip("> ").split("   ")[0].strip() for line in lines[2:lines.index("cliamp")]]
    assert names == ["cliamp radio", "Radio", "Your playlists", "Podcasts", "Plex", "Tidal",
                     "Mixcloud"], lines
    assert "Player" not in lines, lines
    assert any(line.startswith("Open cliamp") and line.endswith("tune open") for line in lines), lines
    assert "secret-token" not in term.text
    term.type("q")
    assert term.finish() == 0, term.text


@test
def while_cliamp_runs_the_menu_shows_the_player(sandbox):
    sandbox.state(running=True)
    term = sandbox.start()
    term.expect("Settings")
    lines = menu_lines(term)
    assert lines[0] == "tune   Playing: Nightfall – Intro (Late Hours)", lines
    assert "Player" in lines and "Open cliamp" not in " ".join(lines), lines
    assert any(line.startswith("Plex") for line in lines), "providers come from cliamp itself"
    term.type("q")
    assert term.finish() == 0, term.text


@test
def a_list_picked_from_the_menu_plays_and_the_menu_stays(sandbox):
    sandbox.state(running=True)
    term = sandbox.start()
    term.expect("Settings")
    for _ in range(4):  # cliamp radio, Radio, Your playlists, Podcasts, then Plex
        term.down()
    term.expect("> Plex")
    term.enter()
    term.expect("Plex: which list?")
    term.expect("Albums")
    term.type("late")
    term.expect("late_")
    term.enter()
    term.expect("Playing: Late night")
    term.expect("Playing: Late night – first track", times=1)  # the menu again, up to date
    assert sandbox.remote_calls("provider.load") == [{"provider": "plex", "playlist": "pl:2"}]
    term.type("q")
    assert term.finish() == 0, term.text


@test
def with_cliamp_closed_a_list_plays_in_the_background(sandbox):
    sandbox.config_toml('[plex]\nurl = "u"\ntoken = "t"\n')
    try:
        term = sandbox.start("play", "plex")
        term.expect("cliamp is not running. Play from Plex:")
        term.enter()  # pick a list here
        term.expect("Plex: which list?")
        term.enter()  # Road trip, the first
        term.expect("Playing: Road trip")
        assert term.finish() == 0, term.text
        assert ["--daemon"] in sandbox.calls(), sandbox.calls()
        assert sandbox.read_state()["running"]
        status, output = sandbox.run("now")
        assert (status, output.strip()) == (0, "Playing: Road trip – first track"), output
        status, output = sandbox.run("quit")  # no terminal: closes without asking
        assert status == 0 and "closed" in output, output
        assert not sandbox.read_state()["running"]
    finally:
        sandbox.stop_background()


@test
def open_hands_the_terminal_to_cliamp_on_the_provider(sandbox):
    sandbox.config_toml('[plex]\nurl = "u"\ntoken = "t"\n')
    term = sandbox.start("play", "plex")
    term.expect("Open cliamp on Plex")
    term.down()
    term.enter()
    term.expect("cliamp's window would open here")
    assert term.finish() == 0, term.text
    assert sandbox.calls()[-1] == ["--provider", "plex"], sandbox.calls()


@test
def a_second_window_is_not_opened(sandbox):
    sandbox.state(running=True)  # running in a window: no background pid
    status, output = sandbox.run("open")
    assert status == 1 and "open in another window" in output, output
    assert not any(call == [] for call in sandbox.calls())


@test
def the_player_keys_work_as_commands(sandbox):
    sandbox.state(running=True)
    status, output = sandbox.run("pause")
    assert status == 0 and sandbox.read_state()["status"]["state"] == "paused", output
    status, output = sandbox.run("next")
    assert status == 0 and "next track" in output and ["next"] in sandbox.calls(), output
    status, output = sandbox.run("louder")
    assert status == 0 and "+3 dB" in output, output
    status, output = sandbox.run("quieter")
    assert status == 0 and "+0 dB" in output, output


@test
def the_player_keys_say_when_cliamp_is_not_running(sandbox):
    status, output = sandbox.run("next")
    assert status == 1 and "cliamp is not running" in output, output
    status, output = sandbox.run("now")
    assert (status, output.strip()) == (1, "cliamp is not running"), output


# ------------------------------------------------------------------ setting up


@test
def add_offers_the_providers_not_set_up_first(sandbox):
    sandbox.config_toml('[plex]\ntoken = "t"\nurl = "u"\n')
    term = sandbox.start("add")
    term.expect("Set up which provider?")
    term.expect("Set up already")
    term.expect("set up already: change it")  # Plex, drawn just after: wait for it too
    new, again = term.text.split("Set up already")[0], term.text.split("Set up already")[1]
    assert "Navidrome" in new and "Plex" not in new.split("New")[1], term.text
    assert "Plex" in again, term.text
    term.enter()  # the first new one: Navidrome
    term.expect("cliamp's window would open here")
    assert term.finish() == 0, term.text
    assert sandbox.calls()[-1] == ["setup", "navidrome"], sandbox.calls()


@test
def playing_from_a_provider_not_set_up_offers_to_set_it_up(sandbox):
    term = sandbox.start("play", "jellyfin")
    term.expect("Jellyfin is not set up in cliamp yet.")
    term.expect("Set up Jellyfin now?")
    term.type("y")
    term.expect("cliamp's window would open here")
    assert term.finish() == 0, term.text
    assert sandbox.calls()[-1] == ["setup", "jellyfin"], sandbox.calls()


@test
def settings_opens_cliamps_own_setup(sandbox):
    status, output = sandbox.run("settings")
    assert status == 0 and sandbox.calls()[-1] == ["setup"], (output, sandbox.calls())


# ------------------------------------------------------------------ the rest


@test
def help_works_without_a_terminal(sandbox):
    status, output = sandbox.run("help")
    assert status == 0 and "tune play" in output, output
    status, output = sandbox.run()
    assert status == 0 and "tune settings" in output, output


@test
def without_cliamp_it_offers_to_install_it(sandbox):
    term = sandbox.start(with_cliamp=False)
    term.expect("cliamp is not installed.")
    term.expect("curl -fsSL https://cliamp.stream/install.sh | sh")
    term.expect("Install cliamp now?")
    term.type("n")
    assert term.finish() == 0, term.text
    status, output = sandbox.run("now", with_cliamp=False)
    assert status == 1 and "cliamp.stream/install.sh" in output, output


@test
def a_window_is_not_closed_from_here(sandbox):
    sandbox.state(running=True)
    status, output = sandbox.run("quit")
    assert status == 1 and "close it there" in output, output


def main():
    show = len(sys.argv) > 2 and sys.argv[1] == "--show"
    tests = [run for run in TESTS if not show or sys.argv[2] in run.__name__]
    failed = 0
    for run in tests:
        try:
            with tempfile.TemporaryDirectory(prefix="tune-test-") as folder:
                sandbox = Sandbox(pathlib.Path(folder))
                try:
                    run(sandbox)
                finally:
                    sandbox.stop_background()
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
