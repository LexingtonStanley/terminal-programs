# tune

Play music in [cliamp](https://cliamp.stream) from a menu: the providers you have set
up and their lists, the player's keys, and setting up another provider. Typing
narrows a long list, so an album among a thousand is a few letters away.

    tune                 open the menu
    tune play [plex]     pick one of a provider's lists and play it
    tune open [plex]     open cliamp's window, on a provider if one is named
    tune now             say what is playing
    tune pause           pause, or play again
    tune next / prev     next track, or the one before
    tune louder / quieter
    tune stop
    tune add [navidrome] set up another provider (cliamp setup)
    tune settings        cliamp's own settings: its look, what it opens on, its tools
    tune quit            close cliamp playing in the background

## What it looks like

    tune   Playing: Nightfall – Low Light (Late Hours)
    Play from
      > cliamp radio              tune play cliamp
        Radio                     tune play radio
        Your playlists            tune play local
        Podcasts                  tune play podcast
        Plex                      tune play plex
        SoundCloud                tune play soundcloud
    Player
        Pause or play             tune pause
        Next track                tune next
        ...
    cliamp
        Set up another provider   tune add
        Settings                  tune settings

Picking Plex lists its playlists and albums; type to narrow them, Enter plays one:

    Plex: which list?   night_
    Playlists
      > Nightdrive                        59 tracks
    Albums
        Nightfall — Late Hours (2001)

The menu stays open afterwards, as a remote control.

## How it works with cliamp

- **Which providers are set up** comes from cliamp itself while it runs, and from
  `~/.config/cliamp/config.toml` otherwise, by cliamp's own rules. Only which settings
  are there is read: passwords and tokens are never shown.
- **While cliamp is open**, in its window or in the background, a list picked here
  plays there, through cliamp's remote control (`cliamp remote call`).
- **While cliamp is closed**, picking a provider asks whether to pick a list here, which
  starts cliamp in the background with no window (`cliamp --daemon`), or to open
  cliamp's window on that provider. `tune quit` closes the background one; a window is
  closed in the window.
- **Set up another provider** offers the ones not set up yet first, then opens cliamp's
  own setup screen for it (`cliamp setup navidrome`). cliamp picks it up the next time
  it starts.
- Podcasts and a few others have nothing to list until you search, which is done in
  cliamp's window.

## Needs

Python 3 and cliamp. Without cliamp, tune offers to install it with cliamp's own
installer, `curl -fsSL https://cliamp.stream/install.sh | sh`, showing the command first.

## Tests

    python3 programs/tune/tests/run_tests.py

cliamp is swapped for `tests/fake_cliamp`, which answers from a state file and plays
nothing.
