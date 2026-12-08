"""Windows message boxes that ask or tell the user something.

Each box is shown by a process of its own, which runs this file: a question then times out by ending that process, and
a message stays on screen after the run ends.
"""

import ctypes
import subprocess
import sys
from collections.abc import Callable
from datetime import timedelta
from enum import IntEnum
from pathlib import Path

TITLE = "AutoHighlights"
# How long a question waits for an answer. Without one, the run goes on, so a run nobody watches never gets stuck.
ANSWER_TIMEOUT = timedelta(minutes=5)
# Starts the box's process without a console window. The flag only exists on Windows: elsewhere, where the tests also
# run, no flag is needed.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# MessageBoxW's icons and window options.
ICON_WARNING = 0x30
ICON_INFORMATION = 0x40
SET_FOREGROUND = 0x10000
TOPMOST = 0x40000


class Buttons(IntEnum):
    """MessageBoxW's sets of buttons."""

    OK = 0x0
    YES_NO = 0x4
    CANCEL_TRY_CONTINUE = 0x6


class Answer(IntEnum):
    """The button clicked, as MessageBoxW returns it."""

    CANCEL = 2
    YES = 6
    NO = 7
    TRY_AGAIN = 10
    CONTINUE = 11


# Asks the user something and returns the answer, or None without one: `ask`, or a fake in the tests.
Ask = Callable[[str, Buttons], Answer | None]
# Tells the user something without waiting: `tell`, or a fake in the tests.
Tell = Callable[[str], None]


def ask(text: str, buttons: Buttons, timeout: timedelta = ANSWER_TIMEOUT) -> Answer | None:
    """Show `text` with `buttons` in front of every window, and return the button clicked. Returns None if nobody
    answers within `timeout`, which closes the box, or if the box can't be shown."""
    try:
        result = subprocess.run(
            _command(text, buttons | ICON_WARNING | TOPMOST | SET_FOREGROUND),
            timeout=timeout.total_seconds(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    try:
        return Answer(result.returncode)
    except ValueError:
        return None


def tell(text: str) -> None:
    """Show `text` in a box that stays until it is closed, without waiting for it. It is not in front of other
    windows, so it never takes the focus from Rocket League."""
    subprocess.Popen(
        _command(text, Buttons.OK | ICON_INFORMATION),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )


def _command(text: str, style: int) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), str(style), TITLE, text]


def show(style: int, title: str, text: str) -> int:
    """Show a message box and return the button clicked, or 0 if it can't be shown."""
    return ctypes.windll.user32.MessageBoxW(None, text, title, style)


if __name__ == "__main__":
    style, title, text = sys.argv[1:]
    sys.exit(show(int(style), title, text))
