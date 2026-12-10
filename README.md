# copyto

Copy a file or folder to or from a machine you have saved, using `scp`.

    copyto               pick a machine, then answer: send or fetch, from where, to which folder, folder or not
    copyto pi            the same, with `pi` already chosen
    copyto add           save a machine
    copyto list          show the saved machines
    copyto rm pi         forget a machine
    copyto edit          open the saved machines in your text editor
    copyto -n            print the scp command instead of running it

## Install

    curl -fsSL https://raw.githubusercontent.com/LexingtonStanley/copyto/main/install.sh | sh

That puts `copyto` in `~/.local/bin` (set `BIN=/some/folder` before `sh` for another
place), and running it again updates it. copyto needs only Python 3 and `scp`;
[yazi](https://yazi-rs.github.io) is optional, for picking paths instead of typing them.

From a clone instead, link it somewhere on your PATH:

    git clone https://github.com/LexingtonStanley/copyto
    ln -s "$PWD/copyto/copyto.py" ~/.local/bin/copyto

## What a copy looks like

    $ copyto
    Machine: pi
    Direction: Send to pi
    From (on this computer, Tab completes) ~/videos/drone
    To (a folder on pi) [~]
    (/home/me/videos/drone is a folder on this computer)
    Folder: Yes
    scp -r /home/me/videos/drone 'pi@pi.local:~'
    Run it?

Up and down (or Enter for the answer already highlighted) answer the menus, `y` and
`n` answer yes or questions in one key, and Tab fills in paths on this computer.

- **To** is always a folder. What you copy keeps its name, so the folder above lands
  as `drone` inside pi's home folder. Copying it there again replaces the old copy.
- **Folder: Yes** adds `-r`, so the whole folder goes with everything in it. The
  answer is worked out for you from this computer; for a fetch you choose.
- The command is shown before it runs, and it is the one you would type yourself.
- Password prompts and the progress meter come from `scp` itself, as usual.

## Picking paths in yazi

Where [yazi](https://yazi-rs.github.io) is installed, each path is picked in it rather
than typed. Paths on this computer use this computer's yazi. Paths on the machine use
the machine's own yazi, run over `ssh -t`, so browsing there is quick and the previews
work.

| Key | In copyto's yazi |
|---|---|
| `l` or Right | go into a folder (`h` or Left goes back out) |
| Enter | pick the file **or folder** under the cursor |
| Space | mark several to copy at once, then Enter |
| `q` | leave yazi and type the path at the usual prompt |

    $ copyto pi
    Machine: pi
    Direction: Send to pi
    From: /home/me/videos/drone
    To: /home/pi/incoming
    Folder: Yes
    scp -r /home/me/videos/drone pi@pi.local:/home/pi/incoming
    Run it?

- yazi opens in the folder copyto was started in on this computer, and in the machine's
  `remote_dir` there.
- A picked path is known to be a folder or a file, so the Folder question is skipped
  and `-r` is added only when needed. This holds for a fetch as well.
- For **To**, picking a file picks the folder it is in. To copy into the folder you are
  looking at, press Enter on anything inside it.
- Without yazi on this computer, or on the machine, the path is typed as before.

Machines live in `~/.config/copyto/machines.json`, which `copyto add` fills in:

    {"machines": {"pi": {"host": "pi.local", "user": "pi", "port": 22,
                         "key": null, "remote_dir": "~"}}}

`key` is an SSH key file to use, or `null` to let ssh pick. `remote_dir` is the
folder offered as the place to send to.

## Tests

    python3 tests/run_tests.py

The tests run copyto in a pretend terminal and check what it asks, what it draws and
what it copies. `scp` is the real one; its `ssh` is swapped for a stand-in that runs
the far end of each copy on this computer, so no second machine or network is needed.
`yazi` is a stand-in too. It picks whatever a test queues with `sandbox.picks(...)`, and
nothing otherwise, so the tests that type paths keep working.
Those tests need `sftp-server` (`sudo apt install openssh-sftp-server`); without it
they are skipped and the rest still run.

    python3 tests/run_tests.py --show <part of a test name>   also print the screen
