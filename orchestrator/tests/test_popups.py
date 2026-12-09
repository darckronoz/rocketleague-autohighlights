import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest

import popups
from popups import ICON_INFORMATION, ICON_WARNING, SET_FOREGROUND, TOPMOST, Answer, Buttons, ask, tell

MINUTE = timedelta(minutes=1)


def shows(monkeypatch, code: str) -> None:
    """Make each box a Python process that runs `code` instead."""
    monkeypatch.setattr(popups, "_command", lambda text, style: [sys.executable, "-c", code])


def test_command_shows_the_box_with_this_file_and_its_style():
    assert popups._command("Hello", 0x40) == [sys.executable, str(Path(popups.__file__).resolve()), "64",
                                              "AutoHighlights", "Hello"]


@pytest.mark.parametrize(("exit_code", "answer"), [(10, Answer.TRY_AGAIN), (11, Answer.CONTINUE), (2, Answer.CANCEL),
                                                    (6, Answer.YES), (7, Answer.NO), (0, None)])
def test_ask_returns_the_button_clicked(monkeypatch, exit_code, answer):
    shows(monkeypatch, f"import sys; sys.exit({exit_code})")

    assert ask("Render it again?", Buttons.CANCEL_TRY_CONTINUE, MINUTE) == answer


def test_ask_shows_the_question_in_front_of_every_window(monkeypatch):
    styles = []
    monkeypatch.setattr(popups, "_command", lambda text, style: styles.append(style) or [sys.executable, "-c", "pass"])

    ask("Render them first?", Buttons.YES_NO, MINUTE)

    assert styles == [Buttons.YES_NO | ICON_WARNING | TOPMOST | SET_FOREGROUND]


def test_ask_returns_none_and_closes_the_box_when_nobody_answers_in_time(monkeypatch):
    shows(monkeypatch, "import time; time.sleep(30)")

    started = time.monotonic()
    assert ask("Anyone there?", Buttons.YES_NO, timeout=timedelta(seconds=0.5)) is None
    assert time.monotonic() - started < 10


def test_ask_returns_none_when_the_box_cannot_be_shown(monkeypatch):
    monkeypatch.setattr(popups, "_command", lambda text, style: ["autohighlights-no-such-command"])

    assert ask("Anyone there?", Buttons.YES_NO, MINUTE) is None


def test_tell_shows_the_message_without_waiting_for_it(monkeypatch):
    started = []
    monkeypatch.setattr(popups, "_command", lambda text, style: [text, style])
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: started.append(command))

    tell("The run stopped.")

    assert started == [["The run stopped.", Buttons.OK | ICON_INFORMATION]]
