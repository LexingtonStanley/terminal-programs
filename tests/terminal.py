"""Shared by the programs' tests: run a program in a pretend terminal, type keys at
it, and read back what it shows, without a real terminal window.

    from terminal import Terminal
    term = Terminal([sys.executable, "copyto.py"], cwd=folder, env=environment)
    term.expect("What")      # wait for text to appear
    term.down(); term.enter()
    status = term.finish()   # wait for it to end
    term.text                # everything shown, colour codes taken out
    term.visible             # the lines left on screen once the codes are acted on
"""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import termios
import time

ROWS, COLUMNS = 30, 120
LAST_SCREEN = ""  # what the newest terminal showed, for printing after a failed test


class Terminal:
    """A program running in a pretend terminal of its own.

    `command` is run in the folder `cwd` with exactly the environment `env`."""

    def __init__(self, command, cwd, env, rows=ROWS, columns=COLUMNS):
        pid, self.master = pty.fork()
        if pid == 0:
            # The program itself. A terminal from pty.fork() is its controlling
            # terminal, so keys such as Ctrl-C reach it the way they would in real use.
            try:
                settings = termios.tcgetattr(0)
                # Set it up the way a fresh terminal window is, whatever the terminal
                # the tests were started from: typed keys echo, Enter ends a line, and
                # each new line starts at the left edge.
                settings[0] |= termios.ICRNL
                settings[0] &= ~termios.INLCR
                settings[1] |= termios.OPOST | termios.ONLCR
                settings[1] &= ~(termios.OCRNL | termios.ONLRET | termios.ONOCR)
                settings[3] |= termios.ISIG | termios.ICANON | termios.ECHO
                termios.tcsetattr(0, termios.TCSANOW, settings)
                os.chdir(cwd)
                os.execve(command[0], command, env)
            except BaseException:
                os._exit(127)
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        self.process, self.columns = pid, columns
        self.screen, self.closed = "", False

    def _read(self, wait):
        """Add whatever the program has printed to the screen. False once it has all been read."""
        if not self.closed and select.select([self.master], [], [], wait)[0]:
            try:
                data = os.read(self.master, 65536)
            except OSError:  # Linux reports a closed terminal as an error
                data = b""
            self.screen += data.decode(errors="replace")
            self.closed = not data
            global LAST_SCREEN
            LAST_SCREEN = self.screen
        return not self.closed

    def expect(self, text, times=1):
        """Wait until `text` has appeared on the screen `times` times, colour codes aside."""
        deadline = time.monotonic() + 15
        while self.text.count(text) < times and self.screen.count(text) < times:
            if self.closed or time.monotonic() > deadline:
                raise AssertionError(f"the program never showed {text!r}. Screen:\n{self.text}")
            self._read(0.05)

    @property
    def text(self):
        """The screen as a person sees it: without the colour and cursor codes."""
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.screen)

    @property
    def visible(self):
        """The lines left on the pretend terminal once its codes have been acted on."""
        lines = rendered(self.screen, self.columns)
        while lines and not lines[-1].strip():  # the cursor may have passed over blank rows below
            lines.pop()
        return "\n".join(line.rstrip() for line in lines)

    def type(self, text):
        os.write(self.master, text.encode())

    def enter(self):
        self.type("\r")

    def down(self):
        self.type("\x1b[B")

    def up(self):
        self.type("\x1b[A")

    def answer_by_entering(self, *questions):
        """Press Enter at each of `questions` in turn, taking the answer offered."""
        for question in questions:
            self.expect(question)
            self.enter()

    def finish(self):
        """Wait for the program to end and return its exit status."""
        deadline = time.monotonic() + 15
        while self._read(0.2):
            if time.monotonic() > deadline:
                raise AssertionError(f"the program did not end. Screen:\n{self.screen}")
        return os.waitstatus_to_exitcode(os.waitpid(self.process, 0)[1])

    def stop(self):
        """Make sure nothing is left running after a failed test."""
        try:
            os.kill(self.process, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.process, 0)
        os.close(self.master)


def rendered(raw, columns=COLUMNS):
    """Work out what a terminal `columns` wide shows for `raw`, for the handful of codes
    the programs use. As in a real terminal, a line longer than the width carries on in
    the next row, unless wrapping has been turned off (ESC[?7l)."""
    lines, row, col, wrap = [""], 0, 0, True
    for token in re.findall(r"\x1b\[[0-9;?]*[A-Za-z]|\r|\n|[^\x1b\r\n]", raw):
        if token.startswith("\x1b["):
            count = int(token[2:-1] or 1) if token[-1] in "FAK" else 0
            if token in ("\x1b[?7l", "\x1b[?7h"):
                wrap = token == "\x1b[?7h"
            elif token[-1] == "F":  # to the start of the line `count` lines up
                row, col = max(0, row - count), 0
            elif token[-1] == "A":  # `count` lines up
                row = max(0, row - count)
            elif token[-1] == "K":  # clear the rest of the line
                lines[row] = lines[row][:col]
        elif token == "\r":
            col = 0
        elif token == "\n":
            row += 1
            while len(lines) <= row:
                lines.append("")
        else:
            if col >= columns:  # past the right-hand edge
                if wrap:
                    row, col = row + 1, 0
                    while len(lines) <= row:
                        lines.append("")
                else:
                    col = columns - 1
            lines[row] = lines[row][:col].ljust(col) + token + lines[row][col + 1:]
            col += 1
    return lines
