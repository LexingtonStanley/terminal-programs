# room

Find what is filling a disk and remove files or folders you no longer need. room puts
the largest things first, lets you look inside folders, and shows the real `rm` command
before deleting anything. The answer offered at that last question is always **No**.

    room                 open the menu
    room disks           show free space on each disk
    room scan [folder]   show the largest things in a folder
    room clean [folder]  pick something to delete
    room help            show the help

On a terminal, `scan` and `clean` offer your home folder when you leave the folder out.
Up and down move through a menu, Enter picks, and Esc or `q` backs out. In a scan, Enter
opens a folder; on a file it prints the full path and size. **Up one folder** goes back.

## What it looks like

    $ room clean ~/Downloads
    Folder: /home/me/Downloads
    /home/me/Downloads — 4.2 GB
      > old images/       3.8 GB
        notes.txt         2.0 KB
        Done              leave room

Pick **old images/** and room offers **Look inside** first. You can instead pick
**Delete whole folder**, which shows and asks:

    rm -r --one-file-system -- '/home/me/Downloads/old images'
    Delete /home/me/Downloads/old images (3.8 GB)? This cannot be undone.
          Yes
        > No

Press Enter to leave it alone, or `y` to run the command shown. room will not delete
`/`, your home folder, or a folder holding your home folder. A failed deletion leaves
what was there and tells you to check the error and its permissions.

## Reading the sizes

Largest comes first. Sizes are the disk space used, as reported by `du`, rather than
the lengths of the files. A scan stays on one disk instead of counting other disks
mounted inside the folder. If some folders cannot be read, room keeps what it found,
warns that the sizes may be too small, and suggests checking permissions.

Without a terminal, `room scan FOLDER` prints that same sorted list and does not open a
menu. `room clean` refuses to run without a terminal because it must ask first. Typed
with no command and no terminal, room prints its help.

## Needs

Python 3.8 or newer, and `df`, `du` and `rm` from GNU coreutils. These are already on a
stock Ubuntu or Debian machine. If one is missing, room says to install it with:

    sudo apt install coreutils

`disks` needs only `df`; `scan` needs only `du`; `clean` uses `du` and needs `rm` only
when you choose to delete. Nothing needs the network. room keeps no settings and makes
no changes except the one confirmed `rm` command in `clean`.

## Tests

    python3 programs/room/tests/run_tests.py
    python3 programs/room/tests/run_tests.py --show <part of a test name>

The tests use a pretend terminal and throwaway home folders. Stand-ins for `df`, `du`
and `rm` record every call; the fake `rm` can remove only paths inside the test sandbox.
The tests need no network and change nothing outside it.
