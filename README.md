# terminal-programs

Small programs for the terminal, each doing one everyday job without friction, and
one menu that holds them all under a name you pick.

    lex                  open the menu (you choose its name when you install)
    lex list             every program, and each one's commands
    lex update           get the newest programs
    lex copyto share     run any program's command through the menu
    copyto share         or run the program on its own, as usual

## Install

    curl -fsSL https://raw.githubusercontent.com/LexingtonStanley/terminal-programs/main/install.sh | sh

It asks what you want to type to open the menu, then puts the programs in
`~/.local/share/terminal-programs` and their commands in `~/.local/bin`. Run it again,
or `lex update`, to update; `lex name <new>` renames the menu. It needs Python 3, and
git, curl or wget to download.

From a clone, `sh install.sh` uses the clone itself, so what you change there is what
runs:

    git clone https://github.com/LexingtonStanley/terminal-programs
    sh terminal-programs/install.sh

## The menu

    lex   (type to narrow it down)
    Files
      > copyto   Copy or move files here, or to, from and between your machines
    Terminal audio
        tune     Play music in cliamp: your providers, lists and player
        Update   get the newest programs

Up and down move, Enter opens a program's commands, Esc goes back, and typing narrows
the list to what mentions it. Each command is shown as you would type it:

    copyto   Copy or move files here, or to, from and between your machines
      > Copy or move                          copyto
        Add a machine                         copyto add
        Share the machines with all of them   copyto share
        ...

## The programs

| Program | | What it does |
|---|---|---|
| [copyto](programs/copyto) | Files | Copy or move files here, or to, from and between your machines, picking them in yazi |
| [tune](programs/tune) | Terminal audio | Play music in cliamp from a menu: your providers and their lists, the player, setting up another provider |

Each lives in `programs/<name>/` with its own README and tests, and runs on its own
by its name.

## Adding a program

[ADDING.md](ADDING.md) has the rules, and `template/` is a working program to start
from.

## Tests

    python3 tests/run_all.py                     everything
    python3 tests/run_tests.py                   the menu, and every program's layout
    python3 programs/<name>/tests/run_tests.py   one program

## Licence

MIT; see [LICENSE](LICENSE).
