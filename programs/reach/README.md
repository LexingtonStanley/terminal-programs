# reach

See whether you can get to another machine and, when you cannot, where the trouble is:
with the machine, with its name, with a port, or with this computer's own connection.
Each check looks a name up, sends three pings and tries one port, then says what it found
in plain words.

    reach                  check a machine: pick one, or type its name or address
    reach pi.local         is it up? Is its name found, does it answer a ping
    reach pi.local 22      the same, and is port 22 open
    reach me               is the trouble with this computer? Its address, the router,
                           names, and the wider network
    reach wait pi.local    check every few seconds until it is up
    reach wait pi.local 22 the same, until port 22 is open
    reach help             show this help

## What it looks like

    $ reach pi.local 22
    pi.local, port 22
      Name      192.168.1.23
      Ping      3 of 3 answered, 2.0 ms
      Port 22   open, 1.9 ms
    Up, and port 22 is open.

    $ reach pi.local 8080
    pi.local, port 8080
      Name      192.168.1.23
      Ping      3 of 3 answered, 2.0 ms
      Port 8080 closed: nothing is listening on it
    pi.local is up, but nothing is listening on port 8080.
      The machine is on. Start the program that should answer on the port, or check the port number.

    $ reach nas.local
    nas.local
      Name      not found
    Not reachable: no address was found for nas.local.
      Check the name is right, or use the machine's address instead.
      The router at 192.168.1.1 answers, so this computer's own connection is fine.

The last line is the step that saves the guesswork. When nothing answers, reach pings the
router as well, so that it can tell a machine that is off from a computer that has lost
its own connection:

      The router at 192.168.1.1 does not answer a ping either, so the trouble may be with
      this computer's own connection. Try `reach me`.

## What a check does

- **Name**: the addresses the name has, looked up with `getent`. A name that is typed as
  an address is not looked up.
- **Ping**: three pings, and how many answered. A machine may be on and not answer them,
  which is why a port is the surer test.
- **Port**: what became of connecting to the port you gave. *Open* means something is
  listening. *Closed* means the machine answered that nothing is listening there, so it is
  on. *No answer* means a firewall may be in the way, or the machine is off.
- A name with both an IPv4 address and an IPv6 one is tried on the first, then on the
  other if nothing at all answered.

A machine is **up** when it answered a ping or said anything about a port. The exit
status is 0 when it is up and its port, if you gave one, is open, and 1 otherwise, so
this waits for a machine that can be logged in to:

    reach pi.local 22 && ssh pi.local

## The menu

Typed on its own, reach asks what to do:

    reach
      > Check a machine        reach check
        Is it this computer?   reach me
        Wait until it is up    reach wait
        Help                   reach help

**Check a machine** then asks which, offering the ones it already knows of:

    Which machine?
      > pi.local          checked last, port 22
        nas.local         saved in copyto, port 2222
        192.168.1.1       the router this computer connects through
        Another machine   type its name or address

Enter takes the machine checked last. The eight machines checked lately are remembered,
in `~/.local/share/reach/recent.json` (delete the file to forget them). Machines saved
in [copyto](../copyto) are offered too, with the port copyto would use, so reach can say
whether copying to one will get through.

For **Another machine** you type a name or address (the router's address is offered as
the answer), then say whether to try a port as well:

    Which machine? [192.168.1.1] pi.local
    Try a port too?
      > None    just see whether it answers a ping
        22      ssh: logging in and copying files to it
        443     https: secure web pages
        80      http: web pages
        8080    a web app being developed
        Other   type a port number

A machine picked from the list is checked as it stands, without asking anything more.
Esc or q backs out of any question.

## Is it this computer?

When something will not connect, `reach me` checks this computer from the bottom up:

    $ reach me
    This computer
      Address   192.168.1.20 on wlan0
      Router    192.168.1.1 answers, 1.5 ms
      Names     example.com is found
      Outside   example.com answers on port 443, 39 ms
    Your connection works.

Each line says what that step found, and when one fails reach says what it usually means
and what to try: the Wi-Fi or the cable, the router, the name server, or the network
wanting you to sign in first. `reach me example.org` tries getting to another machine
instead.

## Waiting for a machine

`reach wait pi.local` keeps checking, one ping every two seconds or so, until the machine
answers, and then says how long it took. With a port it waits for the port to be open,
which is what to do after restarting a machine you want to log in to:

    $ reach wait pi.local 22
    Waiting for pi.local, port 22. Ctrl-C stops.
      4 s: answering, but port 22 is not open yet
    pi.local answers on port 22 after 7 seconds.

It gives up after ten minutes. Ctrl-C stops it sooner.

## Needs

Python 3.8 or newer, and three programs that come with Ubuntu and Debian: `ping`
(`iputils-ping`), `getent` (`libc-bin`) and `ip` (`iproute2`). If one is missing, reach
says which one and how to install it, as `sudo apt install iputils-ping` on Ubuntu, and
carries on with what it can. On a system where `ping` is not allowed to send, reach says
so rather than blaming the machine, and a port still shows whether it is on.

A check sends three pings to one machine and makes one connection to it. When nothing
answers, it pings the router too. That is all: reach never searches a network.

## Tests

    python3 programs/reach/tests/run_tests.py

The tests run reach in a pretend terminal, with stand-ins for `ping`, `getent` and `ip`
that answer however a test says. Every port tried is on the computer running the tests, so
the tests need no network and change nothing.

    python3 programs/reach/tests/run_tests.py --show <part of a test name>   also print the screen

## Licence

MIT; see [LICENSE](../../LICENSE).
