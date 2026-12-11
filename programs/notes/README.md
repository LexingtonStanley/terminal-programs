# notes

Write down and find quick notes from the terminal, one file a day. Each note is a
line with the time in front, so a day reads like a small log. Writing only ever adds
a line; nothing is deleted unless you edit the file yourself.

    notes                open the menu
    notes add <text>     write a note (notes add on its own asks for it)
    notes today          read today's notes
    notes day [<date>]   read one day's notes (pick a day when none is given)
    notes search <word>  find a word in your notes
    notes list           the days you wrote notes
    notes edit [<date>]  open a day in your text editor
    notes help           show this help

Notes are kept in `~/.local/share/notes/`, one file a day, named after the day:
`2026-12-10.md`.

## What it looks like

    $ notes add "buy milk, bin day is Thursday"
    Noted in 2026-12-10.

    $ notes add
    Note? phone the dentist
    Noted in 2026-12-10.

    $ notes today
    09:15  buy milk, bin day is Thursday
    10:02  phone the dentist

    $ notes search milk
    2026-12-10  09:15  buy milk, bin day is Thursday

    $ notes list
    2026-12-10  2 notes
    2026-12-09  1 note

- **`notes add`** with no note asks for one; piped input is taken too
  (`echo "meeting at 3" | notes add`), so it works in scripts and cron.
- **`notes day`** with no day offers the days that have notes, newest first.
  `today` and `yesterday` are accepted, as is any `YYYY-MM-DD`.
- **`notes search`** looks through every day, and shows which day each hit is from.
- **`notes edit`** opens the day in `$EDITOR` (or `$VISUAL`, then `nano`) for longer
  notes or fixing a typo.

## Needs

Python 3. Nothing else, unless you use `notes edit`, which opens your editor. Without
one, notes says how to install `nano`.

## Tests

    python3 programs/notes/tests/run_tests.py

The tests run notes in a pretend terminal and check what it asks, what it writes and
what it prints. Each test gets a throwaway home folder, so nothing real is read or
changed; the editor is swapped for a stand-in.

    python3 programs/notes/tests/run_tests.py --show <part of a test name>   also print the screen
