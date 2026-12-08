"""In-memory stand-ins for the matches table and the jobs, so the stages run without Docker, the game or the DB."""

import logging
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from autohighlights_common.matches import MatchProgress, MatchStatus, WaitingMatch

from popups import Answer, Buttons
from run_pipeline import STAGES
from stages import Run
from steps import Step, StepResult

# A fake job run: it changes the matches as the real job would, and returns how it ended.
Job = Callable[["FakeMatches"], StepResult]


def match(status: MatchStatus, **fields) -> MatchProgress:
    return replace(MatchProgress(uuid4(), status, 0, False, False, None), **fields)


class FakeMatches:
    """The matches table, oldest first, with the queries the orchestrator reads. Calling it opens it, as
    `MatchRepository.from_env` and `with` do."""

    def __init__(self, *matches: MatchProgress):
        self.rows = dict(enumerate(matches, start=1))
        # The status each match waiting for the user goes back to.
        self.resume: dict[int, MatchStatus] = {}

    def __call__(self) -> "FakeMatches":
        return self

    def __enter__(self) -> "FakeMatches":
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def next_match(self, status: MatchStatus, without_title: bool = False) -> SimpleNamespace | None:
        waiting = self._waiting_in(status, without_title)
        return SimpleNamespace(id=waiting[0]) if waiting else None

    def count_waiting(self, status: MatchStatus, without_title: bool = False) -> int:
        return len(self._waiting_in(status, without_title))

    def next_upload(self) -> SimpleNamespace | None:
        waiting = self._waiting_upload()
        return SimpleNamespace(match_id=waiting[0]) if waiting else None

    def count_uploads(self) -> int:
        return len(self._waiting_upload())

    def processing_uploads(self) -> list[MatchProgress]:
        return [row for row in self.rows.values() if row.status == MatchStatus.EDITED and row.thumbnail_set]

    def progress(self, match_id: int) -> MatchProgress:
        if match_id not in self.rows:
            raise LookupError(f"Match {match_id} does not exist.")
        return self.rows[match_id]

    def count(self) -> int:
        return len(self.rows)

    def wait_for_user(self, match_id: int, reason: str) -> None:
        self.resume[match_id] = self.rows[match_id].status
        self.change(match_id, status=MatchStatus.WAITING_FOR_USER, error=reason)

    def waiting_for_user(self) -> list[WaitingMatch]:
        return [WaitingMatch(match_id, self.rows[match_id].ballchasing_id, self.rows[match_id].error)
                for match_id in self.resume]

    def resume_waiting(self) -> int:
        for match_id, status in self.resume.items():
            self.change(match_id, status=status, error=None)
        resumed, self.resume = len(self.resume), {}
        return resumed

    def change(self, match_id: int, **fields) -> None:
        self.rows[match_id] = replace(self.rows[match_id], **fields)

    def statuses(self) -> list[MatchStatus]:
        return [row.status for row in self.rows.values()]

    def _waiting_in(self, status: MatchStatus, without_title: bool) -> list[int]:
        return [match_id for match_id, row in self.rows.items()
                if row.status == status and not (without_title and row.titled)]

    def _waiting_upload(self) -> list[int]:
        return [match_id for match_id, row in self.rows.items()
                if row.status == MatchStatus.EDITED and row.titled and not row.thumbnail_set]


STAGE_OF = {stage.step.name: stage for stage in STAGES}
# What each stage's job writes about the match it takes when it succeeds.
SUCCESS = {
    "downloader": {"status": MatchStatus.DOWNLOADED},
    "renderer": {"status": MatchStatus.RENDERED},
    "editor": {"status": MatchStatus.EDITED},
    "metadata": {"titled": True},
    "uploader": {"thumbnail_set": True},
}


def takes_next(job: str, exit_code: int = 0, last_line: str = "", **fields) -> Job:
    """A run of the stage's job that writes `fields` on the match it takes, if one waits, and exits with `exit_code`
    after printing `last_line`."""

    def run(matches: FakeMatches) -> StepResult:
        match_id = STAGE_OF[job].queue.next_match(matches)
        if match_id is not None and fields:
            matches.change(match_id, **fields)
        return StepResult(exit_code, last_line)

    return run


def succeeds(job: str) -> Job:
    return takes_next(job, **SUCCESS.get(job, {}))


def scrapes(*new: MatchProgress, last_line: str = "") -> Job:
    """A run of the scraper that adds `new` to the matches."""

    def run(matches: FakeMatches) -> StepResult:
        for row in new:
            matches.rows[len(matches.rows) + 1] = row
        return StepResult(0, last_line)

    return run


def exits(exit_code: int, last_line: str = "") -> Job:
    """A run that changes nothing."""
    return lambda matches: StepResult(exit_code, last_line)


class FakeJobs:
    """A fake `run_step`. Each run of a job takes the next of its `queued` runs, or else succeeds."""

    def __init__(self, matches: FakeMatches, **queued: list[Job]):
        self.matches = matches
        self.queued = queued
        self.calls: list[str] = []

    def __call__(self, step: Step, log: logging.Logger) -> StepResult:
        log.info("%s.", step.description)
        self.calls.append(step.name)
        queued = self.queued.get(step.name)
        job = queued.pop(0) if queued else succeeds(step.name) if step.name in STAGE_OF else exits(0)
        return job(self.matches)


class FakeUser:
    """A fake `ask`. Each question gets the next of `answers`, or no answer once they run out."""

    def __init__(self, *answers: Answer | None):
        self.answers = list(answers)
        self.questions: list[tuple[str, Buttons]] = []

    def __call__(self, text: str, buttons: Buttons) -> Answer | None:
        self.questions.append((text, buttons))
        return self.answers.pop(0) if self.answers else None


def fake_run(log: logging.Logger, jobs: FakeJobs, waits: list[float] | None = None, user: FakeUser | None = None,
             told: list[str] | None = None) -> Run:
    """A run of the fake jobs on their matches table. It adds each wait to `waits` instead of sleeping, asks `user`,
    who answers nothing by default, and adds what it tells the user to `told`."""
    return Run(
        log,
        open_matches=jobs.matches,
        execute=jobs,
        sleep=(waits if waits is not None else []).append,
        ask=user or FakeUser(),
        tell=(told if told is not None else []).append,
    )
