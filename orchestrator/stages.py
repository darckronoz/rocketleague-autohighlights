"""The pipeline's stages: each runs one job, which handles one match per run, until a batch of matches got through it.

The orchestrator can't tell a job which match to take: each job takes the oldest match waiting for it. The orchestrator
reads that match from the DB before the run and again after it, and the change tells it how the run went.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from uuid import UUID

import psycopg

from autohighlights_common.matches import MatchProgress, MatchRepository, MatchStatus

from steps import RunStep, RunStopped, Step, run_step, start_step

OpenMatches = Callable[[], MatchRepository]
NextMatch = Callable[[MatchRepository], int | None]


@dataclass(frozen=True)
class Stage:
    """A job that takes one match per run. Its step's description says what a run does, as in "Rendering", and `done`
    what it did, as in "Rendered". `next_match` returns the ID of the match the job takes next, or None if none
    waits."""

    step: Step
    done: str
    next_match: NextMatch


@dataclass(frozen=True)
class FailedMatch:
    ballchasing_id: UUID
    job: str
    error: str


@dataclass
class StageResult:
    stage: Stage
    done: int = 0
    failed: list[FailedMatch] = field(default_factory=list)

    @property
    def handled(self) -> int:
        """How many matches got through the stage, done or failed."""
        return self.done + len(self.failed)


def waiting_in(status: MatchStatus, without_title: bool = False) -> NextMatch:
    """The match a job that claims the oldest match in `status` takes next. See `MatchRepository.claim_next`."""

    def next_match(matches: MatchRepository) -> int | None:
        match = matches.next_match(status, without_title)
        return match.id if match else None

    return next_match


def waiting_upload(matches: MatchRepository) -> int | None:
    """The match the uploader uploads next."""
    upload = matches.next_upload()
    return upload.match_id if upload else None


def read_db[T](open_matches: OpenMatches, query: Callable[[MatchRepository], T]) -> T:
    """Run `query` on a connection of its own. No connection is held while a job runs, which can take many minutes."""
    try:
        with open_matches() as matches:
            return query(matches)
    except (psycopg.Error, LookupError) as error:
        raise RunStopped(f"DB error: {error}") from error


def run_stage(stage: Stage, batch_size: int, result: StageResult, log: logging.Logger,
              open_matches: OpenMatches = MatchRepository.from_env, run: RunStep = run_step) -> None:
    """Run the stage's job, one match at a time, until `batch_size` matches got through it, done or failed, or none
    waits for it. A failed match counts, and the stage goes on with the next one. A failed render attempt doesn't
    count: the renderer takes the same match again, and fails it on its last attempt.

    Updates `result` as it goes, so a run that stops still reports what the stage did. Raises RunStopped if a run
    leaves its match as it was: then the fault is the setup's, not the match's, and the next match would fail too.
    """
    while result.handled < batch_size:
        waiting = read_db(open_matches, lambda matches: _next_with_progress(stage, matches))
        if waiting is None:
            break
        match_id, before = waiting
        description = f"{stage.step.description} match {result.handled + 1} of {batch_size}: {before.ballchasing_id}"
        exit_code = start_step(replace(stage.step, description=description), log, run)
        after = read_db(open_matches, lambda matches: matches.progress(match_id))

        if after == before:
            raise RunStopped(f"{stage.step.name} exited with code {exit_code} and match {after.ballchasing_id} is "
                             f"still {after.status}. Its output above says why.")
        if after.status == MatchStatus.FAILED:
            failed = FailedMatch(after.ballchasing_id, stage.step.name, after.error or "No reason was stored.")
            result.failed.append(failed)
            log.warning("Failed: %s: %s", failed.ballchasing_id, failed.error)
        elif after.render_attempts > before.render_attempts:
            log.warning("Trying %s again: its render attempt %d failed.", after.ballchasing_id, after.render_attempts)
        else:
            result.done += 1
            log.info("%s: %s.", stage.done, after.ballchasing_id)


def _next_with_progress(stage: Stage, matches: MatchRepository) -> tuple[int, MatchProgress] | None:
    match_id = stage.next_match(matches)
    return None if match_id is None else (match_id, matches.progress(match_id))


def check_processing(uploader: Step, log: logging.Logger, open_matches: OpenMatches = MatchRepository.from_env,
                     run: RunStep = run_step) -> None:
    """If videos wait on YouTube's processing and none waits to be uploaded, run the uploader once more. It marks
    uploaded the videos YouTube finished processing, so the cleaner deletes their files, and has nothing to upload.

    Raises RunStopped if it fails and none of those videos changed. It also fails when YouTube could not process a
    video, which it marks failed: that is the video's fault, and the run goes on.
    """
    def processing(matches: MatchRepository) -> int:
        return 0 if matches.next_upload() else len(matches.processing_uploads())

    before = read_db(open_matches, processing)
    if not before:
        return
    exit_code = start_step(uploader, log, run)
    if exit_code != 0 and read_db(open_matches, processing) == before:
        raise RunStopped(f"{uploader.name} exited with code {exit_code}. Its output above says why.")


def log_summary(results: list[StageResult], log: logging.Logger) -> None:
    """Each stage's count of matches done and failed, then every failed match with its error."""
    if not results:
        return
    log.info("Summary:")
    for result in results:
        failed = f", {len(result.failed)} failed" if result.failed else ""
        log.info("  %s: %d%s.", result.stage.done, result.done, failed)
    for result in results:
        for match in result.failed:
            log.info("  Failed in the %s: %s: %s", match.job, match.ballchasing_id, match.error)
