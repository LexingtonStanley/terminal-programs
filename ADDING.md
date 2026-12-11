# Adding a program

Every program here does one everyday job with no friction: type its name and it asks
only what it must, in plain words, offering the likely answer. This page is the whole
set of rules; `template/` is a working program that follows them.

## Start from the template

    name=tidy                       # one short lowercase word: the command you type
    cp -r template "programs/$name"
    cd "programs/$name"
    mv skeleton.py "$name.py"
    sed -i "s/skeleton/$name/g" "$name.py" program.json README.md tests/run_tests.py
    python3 tests/run_tests.py      # the template's own tests pass before you start

Then make it do its job, and change the tests, the README and program.json to match.

## What a program is

    programs/<name>/
        <name>.py          the program: one file, executable, Python 3 standard library only
        program.json       how the menu shows it
        README.md          what it is for, how it is used, what it needs
        tests/run_tests.py its tests, run in a pretend terminal
        tests/fake_<prog>  stand-ins for programs it runs, when the tests need them

- **One file.** `<name>.py` holds everything it needs, so it runs when copied anywhere
  on its own (copyto copies itself to other machines). That is why the few helpers
  for menus and questions are repeated in each program rather than shared: copy them
  from the template.
- **Its second line is its marker**, `# terminal-programs: <name>`. The installer
  replaces a file carrying the marker, and leaves anything else alone.
- **No packages to install.** Python's standard library only. A program it drives,
  such as `cliamp` or `scp`, is checked for, and when it is missing the program says
  how to get it, or offers to.
- **Its name is its command**, and must not already be a common command.

## program.json

    {
      "category": "Files",
      "summary": "Copy or move files here, or to, from and between your machines",
      "actions": [
        {"label": "Copy or move", "args": []},
        {"label": "Add a machine", "args": ["add"]}
      ]
    }

- `category` groups programs in the menu. Reuse one that fits before making another:
  Everyday, Files, Terminal audio, System, Network, Developer.
- `summary` is one line, at most 70 characters, saying what it does for you.
- `actions` are the program's own commands, in the order its own menu shows them.
  The first is what picking the program does; usually `[]`, the program's own menu.
  Each `args` is exactly what you would type after the program's name.

## How it behaves

- **Typed with nothing after it, it opens its menu.** Every menu entry is also a
  command you can type (`copyto share`), so the menu teaches the commands.
- **Ask, do not require.** A command missing something it needs asks for it, with the
  likely answer filled in, rather than failing with a usage line. Paths can be picked
  or typed; offer what is already known (saved settings, what is running, what is
  installed) before asking to type anything.
- **Show the real command before running anything that changes things**, and ask
  "Run it?" first; delete or overwrite nothing without a question whose answer offered
  is the safe one.
- **Without a terminal** (piped, in a script), never wait for a key: `help` and
  `--help` print the help and exit 0, and a command missing what it needs says so and
  exits non-zero.
- **Esc or q backs out** of a menu; Ctrl-C quits with status 130.
- **Settings** live in `~/.config/<name>/`, anything else it keeps in
  `~/.local/share/<name>/`. Never print a password, token or key, even one read from
  another program's settings.
- **Words:** short sentences, plain words, no jargon the user did not type first. Say
  what happened and what to do next. Colour only through `paint()`, which honours
  `NO_COLOR` and plain output.

## Tests

Tests run the program in a pretend terminal (`tests/terminal.py`), press keys at it and
read the screen. Each gets a throwaway home folder. Programs it runs are swapped for
stand-ins (`tests/fake_<prog>`, put first on the PATH the test gives it), so the tests
need no network, no real account and change nothing on the machine.

Test what someone would do: open the menu and pick, type a command, back out, run it
without a terminal, and every question that guards against losing something.

    python3 programs/<name>/tests/run_tests.py
    python3 tests/run_tests.py          # the menu's tests, which check every program's layout

## Before it is done

- [ ] `python3 programs/<name>/tests/run_tests.py` passes, and so does `python3 tests/run_tests.py`
- [ ] typed alone it opens its menu, and every menu entry is also a command
- [ ] `<name> --help` works without a terminal
- [ ] program.json lists the same commands as its menu
- [ ] its README says what it is for, shows it in use, and says what it needs
- [ ] nothing outside `programs/<name>/` changed
