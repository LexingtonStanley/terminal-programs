# chores

Have your computer do things by itself: run a command or script, give an agent a job,
or remind you of something, at set times, every so often, or once. chores asks what and
when in plain words, shows when it will next run, and keeps what each run printed. One
menu shows your chores and everything else of yours that runs by itself: your crontab
and your own systemd timers.

    chores                  open the menu
    chores list             every chore here: when each runs next, how its last run went
    chores add [command | agent | reminder]
                            set up a new chore: asks what it does and when
    chores run <chore>      run it now and show what it printed
    chores show <chore>     what it does, when, and what its last run printed
    chores change <chore>   change when it runs, what it does, or whether it tells you
    chores pause <chore>    stop it running for now      chores resume <chore>  start it again
    chores remove <chore>   remove it for good
    chores on <machine> [<command>]
                            the same on another of your machines (the ones copyto knows)
    chores help             show this help

A chore's name is enough from its first letters: `chores run back` runs `backup`.

## What it looks like

    $ chores add command
    What should it run? (a script, or a command as you would type it) ~/bin/backup.sh
    Run it in which folder? [~/bin]
    When should it run?       > Every day
    At what time? (several with commas: 9:00, 17:30) [09:00] 7:30
    Tell you on the desktop?  > If it fails
    Call it what? (you type it to run, change or remove it) [backup]

      does    runs /home/you/bin/backup.sh
      in      ~/bin
      when    every day at 07:30
      next    tomorrow at 07:30, then Sunday at 07:30, then Monday at 07:30
      tells   you if it fails

    Set up backup?            > Yes
    backup is set up. `chores run backup` tries it now, `chores show backup` shows how it went.

    $ chores list
    Your chores
      backup        every day at 07:30 · next tomorrow at 07:30 · ran ok 14h ago
      inbox-brief   weekdays at 08:30 · next Monday at 08:30 · not run yet
      call-dentist  once, Tuesday at 09:00 · next Tuesday at 09:00 · not run yet
    Also running by itself
      photos-sync      timer · next in 12 min · last ran 48 min ago
      ~/bin/sync.sh    cron */5 * * * * · next in 3 min

## Three kinds of chore

- **A command or script.** Type a script's path (Tab completes it) or any command line,
  pipes and all. A script runs from its own folder unless you pick another; one that is
  not executable is run with the program its `#!` line names, or `python3` or `sh`.
- **A job for an agent.** chores offers the agents it finds: Claude Code
  (`claude -p`), Codex (`codex exec`), OpenCode (`opencode run`) and pi (`pi -p`).
  Say what it should do and which folder it works in; the agent's answer is kept like
  any other output, and by default the desktop tells you when it has finished. The
  agent works with the permissions its own settings give it, with no one there to
  approve anything, so check what it is allowed to do before you schedule it.
- **A reminder.** A note on the desktop at the time you choose, which stays until you
  close it. Offered where there is a desktop to show it on.

## When

- every day, weekdays, or one day a week, at one or more times
- every 5, 10, 15 or 30 minutes, every hour, or every 2, 3, 6 or 12 hours
- once: `18:30`, `tomorrow 9am`, `fri 9:00`, `in 20 min`, `24/12 18:00`, `2027-03-05 07:30`
- when the computer starts
- typed in cron's style (`*/15 9-17 * * 1-5`, `@daily`) or systemd's
  (`Mon..Fri *-*-* 08:30`)

Before anything is set up, chores shows its next three runs, so a typo in a time shows
up then and not a week later.

## How it works

Each chore is a pair of systemd units in your own account,
`~/.config/systemd/user/chores-<name>.timer` and `.service`, so no password is needed and
they are ordinary units: `systemctl --user` and `journalctl --user` work on them too.
Because of that:

- **A run missed while the computer was off or asleep happens as soon as it is back**
  (`Persistent=true`), which matters on a laptop.
- **What each run printed is kept** in the journal, and `chores show` prints the newest.
- **A chore runs with the PATH you had when you set it up**, so a command that works in
  your terminal works in the chore. (The usual surprise with cron is that it does not.)
- **Chores keep running when you log out**, once systemd is allowed to keep your
  account's services running (`loginctl enable-linger`). chores checks, and if it is
  not, offers to run that for you (it needs your password once).

`chores change` rewrites the chore's two files; `chores remove` deletes them. Your
crontab and timers that chores did not make are listed but left alone: pick one in the
menu to see what it runs and what it last printed.

## Other machines

`chores on <machine>` opens chores on one of the machines copyto knows, over ssh, so a
long or heavy job can be scheduled on a server that is always on. If chores is not
there yet, it offers to copy itself to `~/.local/bin/chores` on that machine. Anything
after the machine's name is the command run there: `chores on lexbox list`.

## Needs

Python 3 and a Linux computer that starts with systemd (most do). Reminders and
desktop notes need `notify-send` (package `libnotify-bin`). Other machines need ssh.

## Tests

    python3 programs/chores/tests/run_tests.py

The tests run chores in a pretend terminal with stand-ins for systemctl, journalctl,
crontab, loginctl, ssh, sudo, notify-send and claude. The systemctl stand-in runs a
chore's command the way systemd reads it from the unit file, so quoting is checked end
to end. Each test gets a throwaway home folder: no real timer is set up and nothing is
sent anywhere.

    python3 programs/chores/tests/run_tests.py --show <part of a test name>   also print the screen
