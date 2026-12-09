"""In-memory stand-ins for the matches table and the jobs, so the stages run without Docker, the game or the DB."""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from autohighlights_common.matches import MatchProgress, MatchStatus, WaitingMatch

from popups import Answer, Buttons
from readiness import CHECK
from run_pipeline import STAGES
from settings import EXAMPLE_FILE, RunSettings, check_settings, read_settings_file
from stages import Run
from steps import Step, StepResult

# settings.toml as copied from settings.example.toml, with every default, and checked.
EXAMPLE_SETTINGS = read_settings_file(EXAMPLE_FILE)
SETTINGS = check_settings(EXAMPLE_SETTINGS)

# A fake job run: it changes the matches as the real job would, and returns how it ended.
Job = Callable[["FakeMatches"], StepResult]


def match(status: MatchStatus, **fields) -> MatchProgress:
    return replace(MatchProgress(uuid4(), status, 0, False, False, None), **fields)


class FakeMatches:
    """The matches table, oldest first, with the queries the orchestrator reads. Calling it opens it, as
    `MatchRepository.from_env` and `with` do. With `locked`, another run holds the run lock."""

    def __init__(self, *matches: MatchProgress, locked: bool = False):
        self.rows = dict(enumerate(matches, start=1))
        # The status each match waiting for the user goes back to.
        self.resume: dict[int, MatchStatus] = {}
        self.locked = locked

    def __call__(self) -> "FakeMatches":
        return self

    def __enter__(self) -> "FakeMatches":
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def try_lock(self, name: str) -> bool:
        return not self.locked

    def lock_held(self, name: str) -> bool:
        return self.locked

    def count_by_status(self) -> dict[MatchStatus, int]:
        counts = {status: 0 for status in MatchStatus}
        for row in self.rows.values():
            counts[row.status] += 1
        return counts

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
SCRAPE_COUNT = "SCRAPE_COUNT="
NO_NEW_REPLAYS = "No new ranked-doubles pro replays in the last 7 days."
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


def exits(exit_code: int, last_line: str = "") -> Job:
    """A run that changes nothing."""
    return lambda matches: StepResult(exit_code, last_line)


class FakeJobs:
    """A fake `run_step`. Each run of a job takes the next of its `queued` runs. Otherwise a stage's job succeeds, the
    scraper registers as many of the `new_replays` left on ballchasing as it is asked for, and any other job changes
    nothing. A job's check, its run with --check, takes the next of its `checks`, and is ready once they run out."""

    def __init__(self, matches: FakeMatches, new_replays: int = 0, checks: dict[str, list[Job]] | None = None,
                 **queued: list[Job]):
        self.matches = matches
        self.new_replays = new_replays
        self.checks = checks or {}
        self.queued = queued
        # The name of each step run, followed by --check for a check.
        self.calls: list[str] = []
        # How many new replays each run of the scraper was asked for.
        self.scraped: list[int] = []

    def __call__(self, step: Step, log: logging.Logger) -> StepResult:
        log.info("%s.", step.description)
        if step.command[-1] == CHECK:
            self.calls.append(f"{step.name} {CHECK}")
            checks = self.checks.get(step.name)
            return (checks.pop(0) if checks else exits(0, "Ready:    the settings work."))(self.matches)
        self.calls.append(step.name)
        if step.name == "scraper":
            self.scraped.append(int(next(arg.removeprefix(SCRAPE_COUNT) for arg in step.command
                                         if arg.startswith(SCRAPE_COUNT))))
        queued = self.queued.get(step.name)
        if queued:
            job = queued.pop(0)
        elif step.name in STAGE_OF:
            job = succeeds(step.name)
        elif step.name == "scraper":
            job = self._registers(self.scraped[-1])
        else:
            job = exits(0)
        return job(self.matches)

    def _registers(self, count: int) -> Job:
        """A run of the scraper that registers up to `count` of the new replays left, as ready matches."""

        def run(matches: FakeMatches) -> StepResult:
            added = min(count, self.new_replays)
            self.new_replays -= added
            for _ in range(added):
                matches.rows[len(matches.rows) + 1] = match(MatchStatus.READY)
            if added == count:
                return StepResult(0, f"Registered: {added} new replays.")
            return StepResult(0, f"Registered {added} of {count}: {NO_NEW_REPLAYS}" if added else NO_NEW_REPLAYS)

        return run


class FakeUser:
    """A fake `ask`. Each question gets the next of `answers`, or no answer once they run out."""

    def __init__(self, *answers: Answer | None):
        self.answers = list(answers)
        self.questions: list[tuple[str, Buttons]] = []
        # How long each question waited for an answer.
        self.timeouts: list[timedelta] = []

    def __call__(self, text: str, buttons: Buttons, timeout: timedelta) -> Answer | None:
        self.questions.append((text, buttons))
        self.timeouts.append(timeout)
        return self.answers.pop(0) if self.answers else None


def fake_run(log: logging.Logger, jobs: FakeJobs, waits: list[float] | None = None, user: FakeUser | None = None,
             told: list[str] | None = None, settings: RunSettings = SETTINGS.run) -> Run:
    """A run of the fake jobs on their matches table, with the run's `settings`. It adds each wait to `waits` instead
    of sleeping, asks `user`, who answers nothing by default, adds what it tells the user to `told`, and passes the
    jobs their settings in an environment of its own."""
    run = Run(
        log,
        open_matches=jobs.matches,
        execute=jobs,
        sleep=(waits if waits is not None else []).append,
        ask=user or FakeUser(),
        tell=(told if told is not None else []).append,
        environ={},
    )
    run.settings = settings
    return run
