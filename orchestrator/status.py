"""What the orchestrator is doing, for the UI. The run, check or job that holds the run lock keeps it in a JSON file in
the logs folder, rewritten as it goes, and removes the file once it releases the lock. A killed run leaves its file
behind: the UI ignores it, as the lock is free, and the next run replaces it.

A run, check or job started with --result also says how it ended, in the file the UI gave it."""

import logging
import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from popups import Answer, Ask, Buttons
from steps import RunStep, Step, StepResult

FILE_NAME = "orchestrator-status.json"
# Windows refuses to replace a file that another process, such as the UI, is reading: how many times to try, and the
# wait between tries.
REPLACE_TRIES = 5
REPLACE_RETRY_SECONDS = 0.05

Mode = Literal["run", "check", "job"]


class RunStatus(BaseModel):
    """What the run holding the run lock is doing."""

    pid: int
    mode: Mode
    # With --job, the job it runs.
    job: str | None = None
    started_at: datetime
    # For a run: how many videos it puts on YouTube, how many it put there so far, and its batch.
    videos: int | None = None
    videos_made: int | None = None
    batch: int | None = None
    # The last step it started, such as "Rendering match 2 of 5: <id> of video 12 (tom)", and when.
    step: str | None = None
    step_started_at: datetime | None = None
    # The question a pop-up waits for an answer to.
    question: str | None = None


class RunResult(BaseModel):
    """How a run, check or job ended: whether it got through it all, what it told the user, as in the pop-up at the
    end, and each match or video that failed in it."""

    succeeded: bool
    notices: list[str] = []
    failed: list[str] = []


def status_file(logs_folder: Path) -> Path:
    return logs_folder / FILE_NAME


def read_status(path: Path) -> RunStatus | None:
    """The status in `path`, or None if there is none, or it can't be read right now."""
    return _read(RunStatus, path)


def read_result(path: Path) -> RunResult | None:
    """The result in `path`, or None if there is none, or it can't be read."""
    return _read(RunResult, path)


def write_result(path: Path, result: RunResult) -> None:
    """Raises OSError if it can't."""
    write_atomically(path, result.model_dump_json())


def write_atomically(path: Path, text: str) -> None:
    """Replace `path` with `text` at once, so a reader sees either the old file or the new one. Raises OSError if it
    can't."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    for retry in range(REPLACE_TRIES):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if retry == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_RETRY_SECONDS)


def _read[M: BaseModel](model: type[M], path: Path) -> M | None:
    try:
        return model.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None


def now() -> datetime:
    return datetime.now().astimezone()


class Progress:
    """Keeps the status file at `path` from `start`, once the run holds the run lock, to `end`, when it releases it.
    Without a `path` it writes nothing. A status it can't write is logged to `log`, and never stops the run."""

    def __init__(self, path: Path | None = None, log: logging.Logger | None = None,
                 clock: Callable[[], datetime] = now):
        self.path = path
        self.log = log
        self.clock = clock
        self._status: RunStatus | None = None
        self._made: Callable[[], int] | None = None

    def start(self, mode: Mode, job: str | None = None, videos: int | None = None,
              made: Callable[[], int] | None = None) -> None:
        """Start the status of the run, check or job, which holds the run lock now. For a run, `videos` is how many
        videos it puts on YouTube, and `made` says how many it put there so far, read again at each change."""
        self._status = RunStatus(pid=os.getpid(), mode=mode, job=job, started_at=self.clock(), videos=videos)
        self._made = made
        self._write()

    def batch(self, number: int) -> None:
        self._update(batch=number)

    def track_steps(self, execute: RunStep) -> RunStep:
        """`execute`, recording each step it starts."""

        def tracked(step: Step, log: logging.Logger) -> StepResult:
            self._update(step=step.description, step_started_at=self.clock())
            return execute(step, log)

        return tracked

    def track_questions(self, ask: Ask) -> Ask:
        """`ask`, recording each question while it waits for an answer."""

        def tracked(text: str, buttons: Buttons, timeout: timedelta) -> Answer | None:
            self._update(question=text)
            try:
                return ask(text, buttons, timeout)
            finally:
                self._update(question=None)

        return tracked

    def end(self) -> None:
        """Remove the status, as the run releases the run lock."""
        if self._status is None:
            return
        self._status, self._made = None, None
        if self.path is None:
            return
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            self._warn(error)

    def _update(self, **changes) -> None:
        """Change the status, once started: before the run holds the lock, another run may hold it, and the file is
        that run's."""
        if self._status is None:
            return
        self._status = self._status.model_copy(update=changes)
        self._write()

    def _write(self) -> None:
        if self.path is None:
            return
        status = self._status
        if self._made is not None:
            status = status.model_copy(update={"videos_made": self._made()})
        try:
            write_atomically(self.path, status.model_dump_json())
        except OSError as error:
            self._warn(error)

    def _warn(self, error: OSError) -> None:
        if self.log:
            self.log.warning("Could not update the status file for the UI: %s", error)
