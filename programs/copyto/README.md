# copyto

Copy or move files and folders on this computer, or to, from or within a machine you
have saved. You pick them in [yazi](https://yazi-rs.github.io) or type them, and the
real command (`cp`, `mv`, `scp` or `ssh`) is shown before it runs.

    copyto               choose what to do: copy or move, here or with a machine
    copyto pi            copy to, from or within `pi`
    copyto scp [pi]      copy to, from or within a machine
    copyto smv [pi]      move to, from or within a machine
    copyto cp            copy on this computer
    copyto mv            move on this computer
    copyto add           save a machine
    copyto list          show the saved machines
    copyto forget pi     forget a saved machine
    copyto edit          open the saved machines in your text editor
    copyto share         put the same machines on all of them, and copyto too
    copyto -n            print the command instead of running it

## Install

copyto comes with [terminal-programs](../..), which installs it and its neighbours in
one go:

    curl -fsSL https://raw.githubusercontent.com/LexingtonStanley/terminal-programs/main/install.sh | sh

That puts `copyto` in `~/.local/bin`, and in the menu, and updating them updates it.
copyto needs only Python 3 and `scp`; [yazi](https://yazi-rs.github.io) is optional, for
picking paths instead of typing them.

copyto is one file, so it also works on its own: copy `copyto.py` anywhere on your PATH
as `copyto`. `copyto share` does exactly that on your other machines.

## What a copy looks like

    $ copyto
    What: Copy to or from a machine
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
  as `drone` inside pi's home folder. If a `drone` is there already, copyto asks
  before writing over it (see [Already there](#already-there)).
- **Folder: Yes** adds `-r`, so the whole folder goes with everything in it. The
  answer is worked out for you from this computer; for a fetch you choose.
- The command is shown before it runs, and it is the one you would type yourself.
- Password prompts and the progress meter come from `scp` itself, as usual.

## The first menu

    What
      > Copy to, from or within a machine   scp, or cp over ssh
        Move to, from or within a machine   scp then delete the original, or mv over ssh
        Copy on this computer               cp
        Move on this computer               mv

**Copy on this computer** and **Move on this computer** ask only from where and to
which folder, then run `cp` (with `-r` for a folder) or `mv`. They need no saved
machine. `copyto cp` and `copyto mv` go straight to them.

**Move to or from a machine** has no single command behind it, because there is no
`smv`. It is the same `scp` as a copy, followed by deleting the original, and the
delete runs only if `scp` finished without an error:

    scp -r /home/me/videos/drone pi@pi.local:/home/pi/incoming && rm -r /home/me/videos/drone
    scp pi@pi.local:/home/pi/log.txt /home/me && ssh pi@pi.local 'rm -- /home/pi/log.txt'

Because the original is deleted, the question before it runs says so, and the answer
it offers is No: `Run it? This is a move: once copied, the original on this computer
is deleted.` A copy never deletes anything.

If the copy fails, copyto says the original was left where it was. It will not move
`/`, a home folder, or a folder holding one; copy those instead.

**Within a machine** is the third answer to Direction, for tidying files on the
machine itself. It runs `cp` or `mv` there over ssh, so nothing passes through this
computer:

    Direction: Within pi
    From: /home/pi/inbox/report.pdf
    To: /home/pi/archive
    ssh pi@pi.local 'mv -- /home/pi/inbox/report.pdf /home/pi/archive'

## Already there

Before anything is written over, copyto looks in the folder copied to, on whichever
computer that is, and asks:

    Already there: a.txt
    Overwrite
        Yes      replace them: files with the same names are written over
      > No       leave them as they are, and copy the other one
        Cancel   copy nothing

- **No** appears when something else is left to copy or move; otherwise the answer
  offered is **Cancel**. A move leaves the original of anything it skipped in place.
- **Yes** for a folder merges the new one into the old one: files with the same names
  are replaced, and anything else in the old folder stays. `mv` will not move a folder
  onto one that has things in it, and says so.
- A **To** typed on the machine that turns out to be a file there is asked for again.

## Picking paths in yazi

Where [yazi](https://yazi-rs.github.io) is installed, each path is picked in it rather
than typed. Paths on this computer use this computer's yazi. Paths on the machine use
the machine's own yazi, run over `ssh -t`, so browsing there is quick and the previews
work.

| Key | In copyto's yazi |
|---|---|
| `l` or Right | go into a folder (`h` or Left goes back out) |
| Enter | pick the file **or folder** under the cursor |
| Space | mark several to copy or move at once, then Enter |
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

## Saved machines

Machines live in `~/.config/copyto/machines.json`. `copyto add` saves one, and so does
**Add a machine** at the bottom of the Machine menu, which then carries on with it:

    {"machines": {"pi": {"host": "pi.local", "user": "pi", "port": 22,
                         "key": null, "remote_dir": "~"}}}

`key` is an SSH key file to use, or `null` to let ssh pick. `remote_dir` is the
folder offered as the place to send to.

## The same machines on all of them

    $ copyto share
    How do your other machines reach this computer? (asked only once)
    Name for this computer [laptop]
    Host name or IP address [laptop]
    Username [me]
    SSH port [22]
    Folder to copy into by default (on this computer) [~]
    Install copyto on pi too, in ~/.local/bin?
    nas: has the list
    pi: has the list, and copyto
    The list: laptop, nas, pi

`copyto share` puts one list on every saved machine, so each of them can copy with
all the others. This computer is in it too, under the name you give it the first
time; each machine leaves itself out of its own menu (`copyto list` marks it).

- A machine one of them has saved that this list lacks is added to it, and shared on.
  Where two lists differ about the same name, the one you run `share` on wins.
- copyto is installed on any machine without it, once you say yes. It needs only
  Python 3 there, which most Linux machines have.
- One that cannot be reached is left out and said so; run `copyto share` again once
  it is on. A list there that cannot be read is left alone.
- `copyto add` offers to share straight after, and `copyto forget` offers to forget
  the machine on the others too, so the lists stay the same.
- `key` is a path, read on each machine; where the file is missing, ssh says so and
  carries on with its usual keys.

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

## Licence

MIT; see [LICENSE](LICENSE).
