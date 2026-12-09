"""The pipeline's stages: each runs one job, which handles one match per run, until a batch of matches got through it.

The orchestrator can't tell a job which match to take: each job takes the oldest match waiting for it. The orchestrator
reads that match from the DB before the run and again after it, and the change tells it how the run went. A run that
leaves its match as it was says with its exit code (a JobExit) what kind of failure it hit, which tells the
orchestrator what to do.
"""

import logging
import os
import time
from collections.abc import Callable, Collection, Iterable, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from uuid import UUID

import psycopg

from autohighlights_common.jobs import JobExit, counted
from autohighlights_common.matches import MatchProgress, MatchRepository, MatchStatus

import popups
from popups import Answer, Ask, Buttons, Tell
from settings import RunSettings
from status import Progress
from steps import RunStep, RunStopped, Step, StepResult, run_step, start_step, stopped

OpenMatches = Callable[[], MatchRepository]


@dataclass(frozen=True)
class Queue:
    """The matches waiting for a job, which takes the oldest first. `next_match` returns the ID of the one it takes
    next, or None if none waits, and `count` how many wait."""

    next_match: Callable[[MatchRepository], int | None]
    count: Callable[[MatchRepository], int]


@dataclass(frozen=True)
class Stage:
    """A job that takes one match per run from its queue. Its step's description says what a run does, as in
    "Rendering", and `done` what it did, as in "Rendered". With `limit_failures`, the stage ends once it failed as many
    matches as the run's settings allow, in a row or in the run, and the run stops once the batch is done: past that,
    something other than the matches is likely at fault, such as the setup, even though the job failed each match.
    Only the render stage has it, so the settings name the renderer."""

    step: Step
    done: str
    queue: Queue
    limit_failures: bool = False


@dataclass(frozen=True)
class MatchNote:
    """A match a job failed or set aside, or finished with a warning, and why."""

    ballchasing_id: UUID
    job: str
    reason: str


@dataclass
class StageResult:
    """What a stage did in the run, over all its batches."""

    stage: Stage
    # The IDs of the matches that got through it.
    done_ids: list[int] = field(default_factory=list)
    failed: list[MatchNote] = field(default_factory=list)
    # Set aside until the user answers: the stage ended at that match.
    waiting: list[MatchNote] = field(default_factory=list)
    # Done, with a problem that didn't stop them, such as a thumbnail YouTube refused.
    warned: list[MatchNote] = field(default_factory=list)
    # How many matches it failed since the last one it got through.
    failed_in_a_row: int = 0

    @property
    def done(self) -> int:
        return len(self.done_ids)

    @property
    def handled(self) -> int:
        """How many matches got through the stage, done or failed."""
        return self.done + len(self.failed)


@dataclass
class Run:
    """One run of the pipeline: what it runs the jobs, uses the DB, waits, reaches the user, passes the jobs their
    settings and tells the UI what it does with, which the tests replace with fakes, its settings, and what it found so
    far."""

    log: logging.Logger
    open_matches: OpenMatches = MatchRepository.from_env
    execute: RunStep = run_step
    sleep: Callable[[float], None] = time.sleep
    ask: Ask = popups.ask
    tell: Tell = popups.tell
    # The steps inherit it, so the jobs read their settings from it.
    environ: MutableMapping[str, str] = field(default_factory=lambda: os.environ)
    # The keys of the .env file, to refuse those that settings.toml replaced.
    dotenv_keys: Collection[str] = ()
    # What the run is doing, for the UI, once it holds the run lock.
    progress: Progress = field(default_factory=Progress)
    # Set once settings.toml is checked, before any step runs.
    settings: RunSettings = field(init=False)
    results: list[StageResult] = field(default_factory=list)
    # What the user needs to know once the run ends, for the pop-up at the end.
    notices: list[str] = field(default_factory=list)
    # Why YouTube takes no more uploads for now, once it says so. Then the run uploads nothing more.
    uploads_paused: str | None = None
    # Why the scraper has no more new replays, once it added fewer than asked for. Then the run asks it for no more.
    no_more_replays: str | None = None
    # Why the run stops once the batch is done, after a stage failed more matches than its failure limit allows.
    halted: str | None = None

    def result(self, stage: Stage) -> StageResult:
        """What the stage did so far in the run. The first time, it is added to the run's results, so they keep the
        order the stages started in."""
        for result in self.results:
            if result.stage is stage:
                return result
        result = StageResult(stage)
        self.results.append(result)
        return result

    def pause_uploads(self, result: StepResult) -> None:
        """Stop uploading for the rest of the run, as YouTube refused more for now as `result` says."""
        self.uploads_paused = result.last_line or "YouTube refused more uploads for now."
        self.log.warning("Uploads paused for this run: %s The videos stay edited, and the next run uploads them.",
                         self.uploads_paused)
        self.notices.append(f"Uploads paused: {self.uploads_paused} The next run uploads the videos left.")


def waiting_in(status: MatchStatus, without_title: bool = False) -> Queue:
    """The queue of a job that claims the oldest match in `status`. See `MatchRepository.claim_next`."""

    def next_match(matches: MatchRepository) -> int | None:
        match = matches.next_match(status, without_title)
        return match.id if match else None

    return Queue(next_match, lambda matches: matches.count_waiting(status, without_title))


def _next_upload(matches: MatchRepository) -> int | None:
    upload = matches.next_upload()
    return upload.match_id if upload else None


# The uploader's queue: the edited matches with a title whose video or thumbnail YouTube doesn't have yet.
UPLOADS = Queue(_next_upload, lambda matches: matches.count_uploads())


def with_db[T](open_matches: OpenMatches, query: Callable[[MatchRepository], T]) -> T:
    """Run `query` on a connection of its own. No connection is held while a job runs, which can take many minutes."""
    try:
        with open_matches() as matches:
            return query(matches)
    except (psycopg.Error, LookupError) as error:
        raise RunStopped(f"DB error: {error}") from error


def matches_count(count: int) -> str:
    return counted(count, "match", "matches")


def describe_wait(wait: timedelta) -> str:
    seconds = round(wait.total_seconds())
    return f"{seconds // 60} min" if seconds >= 60 and seconds % 60 == 0 else f"{seconds} s"


def wait_to_retry(retry: int, step: Step, result: StepResult, run: Run) -> None:
    """Wait before running `step` again for the `retry`th time, after it failed with a temporary error as `result`
    says. Raises RunStopped once the retries in the run's settings are used up."""
    waits = run.settings.retry_waits
    if retry > len(waits):
        raise RunStopped(f"{step.name} failed with a temporary error {counted(retry, 'time')} in a row"
                         f"{result.reason()}")
    wait = waits[retry - 1]
    run.log.warning("Trying the %s again in %s (retry %d of %d): it failed with a temporary error%s", step.name,
                    describe_wait(wait), retry, len(waits), result.reason())
    run.sleep(wait.total_seconds())


def list_problems(kind: str, problems: Iterable[str], run: Run) -> None:
    """Log each problem as `kind: problem`, and add it to what to tell the user."""
    for problem in problems:
        run.log.warning("%s: %s", kind, problem)
        run.notices.append(f"{kind}: {problem}")


def run_job(step: Step, run: Run) -> StepResult:
    """Run a job that doesn't take one match, such as the scraper, and run it again after a wait each time it fails
    with a temporary error. Returns how its last run ended. Raises RunStopped once the retries are used up."""
    retry = 0
    while (result := start_step(step, run.log, run.execute)).exit_code == JobExit.TEMPORARY:
        retry += 1
        wait_to_retry(retry, step, result, run)
    return result


def run_or_stop(step: Step, run: Run) -> StepResult:
    """`run_job`, then raise RunStopped if the job failed."""
    result = run_job(step, run)
    if result.exit_code != 0:
        raise stopped(step, result)
    return result


def run_stage(stage: Stage, limit: int, result: StageResult, run: Run) -> None:
    """Run the stage's job, one match at a time, until `limit` more matches got through it, done or failed, or none
    waits for it. A failed match counts, and the stage goes on with the next one. A failed render attempt doesn't
    count: the renderer takes the same match again, and fails it on its last attempt. Once the stage failed more
    matches than its failure limit allows, it ends, and `run.halted` says why.

    A run that leaves its match as it was and exits with JobExit.TEMPORARY is tried again after a wait, until the
    retries are used up. One that exits with JobExit.NEEDS_USER asks the user what to do: try again, or set the match
    aside until they can fix it, which ends the stage. One that exits with JobExit.YOUTUBE_LIMIT pauses uploads for
    the run, which ends the stage. Any other such run raises RunStopped: then the fault is the setup's, not the
    match's, and the next match would fail too.

    Updates `result` as it goes, so a run that stops still reports what the stage did.
    """
    start, retry = result.handled, 0
    while (taken := result.handled - start) < limit:
        waiting = with_db(run.open_matches, lambda matches: _next_with_progress(stage, matches))
        if waiting is None:
            break
        match_id, before = waiting
        description = f"{stage.step.description} match {taken + 1} of {limit}: {before.ballchasing_id}"
        outcome = start_step(replace(stage.step, description=description), run.log, run.execute)
        after = with_db(run.open_matches, lambda matches: matches.progress(match_id))

        if after != before:
            retry = 0
            _count(stage, match_id, before, after, result, run)
            if halted := _too_many_failures(stage, result, run.settings):
                run.halted = halted
                run.log.warning("The %s stage ends here, and the run stops once the batch is done: %s",
                                stage.step.name, halted)
                break
        elif outcome.exit_code == JobExit.TEMPORARY:
            retry += 1
            wait_to_retry(retry, stage.step, outcome, run)
        elif outcome.exit_code == JobExit.NEEDS_USER:
            retry = 0
            if not _user_fixed(stage, match_id, after, outcome, result, run):
                break
        elif outcome.exit_code == JobExit.YOUTUBE_LIMIT:
            run.pause_uploads(outcome)
            break
        else:
            raise RunStopped(f"{stage.step.name} exited with code {outcome.exit_code} and match "
                             f"{after.ballchasing_id} is still {after.status}{outcome.reason()}")


def _user_fixed(stage: Stage, match_id: int, match: MatchProgress, outcome: StepResult, result: StageResult,
                run: Run) -> bool:
    """Ask the user to fix what the job needs for the match. Returns True if they did, to run the job on it again.
    Sets the match aside until they answer if they choose to go on without it, or don't answer in time. Raises
    RunStopped if they choose to stop the run."""
    job, reason = stage.step.name, outcome.last_line or "It printed no reason."
    timeout = run.settings.answer_timeout
    run.log.warning("The %s needs you for match %s. Asking you what to do.", job, match.ballchasing_id)
    answer = run.ask(
        f"The {job} needs you for match {match.ballchasing_id}:\n\n{reason}\n\n"
        "Fix it, then choose:\n"
        "Try Again: render this match again from the start.\n"
        "Continue: set this match aside, leave the other renders for the next run, and go on with the run. The next "
        "run asks you about this match.\n"
        "Cancel: stop the run.\n\n"
        f"Without an answer within {describe_wait(timeout)}, it works as Continue.",
        Buttons.CANCEL_TRY_CONTINUE,
        timeout,
    )
    if answer == Answer.TRY_AGAIN:
        run.log.info("Trying %s again, as you chose.", match.ballchasing_id)
        return True
    if answer == Answer.CANCEL:
        raise RunStopped(f"you chose to stop it when the {job} needed you for match {match.ballchasing_id}: {reason}")

    with_db(run.open_matches, lambda matches: matches.wait_for_user(match_id, reason))
    result.waiting.append(MatchNote(match.ballchasing_id, job, reason))
    why = "you chose" if answer == Answer.CONTINUE else f"nobody answered within {describe_wait(timeout)}"
    run.log.warning("Waiting for you: %s, as %s. The %s stage ends here: its other matches wait for the next run.",
                    match.ballchasing_id, why, job)
    run.notices.append(f"Match {match.ballchasing_id} waits for you: {reason} The next run asks you about it.")
    return False


def _next_with_progress(stage: Stage, matches: MatchRepository) -> tuple[int, MatchProgress] | None:
    match_id = stage.queue.next_match(matches)
    return None if match_id is None else (match_id, matches.progress(match_id))


def _count(stage: Stage, match_id: int, before: MatchProgress, after: MatchProgress, result: StageResult,
           run: Run) -> None:
    """Count what the job did to the match, which changed."""
    if after.status == MatchStatus.FAILED:
        failed = _add_failed(result, after)
        result.failed_in_a_row += 1
        run.log.warning("Failed: %s: %s", failed.ballchasing_id, failed.reason)
    elif after.render_attempts > before.render_attempts:
        run.log.warning("Trying %s again: its render attempt %d failed.", after.ballchasing_id, after.render_attempts)
    else:
        result.done_ids.append(match_id)
        result.failed_in_a_row = 0
        run.log.info("%s: %s.", stage.done, after.ballchasing_id)
        if after.warning and after.warning != before.warning:
            result.warned.append(MatchNote(after.ballchasing_id, stage.step.name, after.warning))
            run.log.warning("Warning for %s: %s", after.ballchasing_id, after.warning)
            run.notices.append(f"Warning for match {after.ballchasing_id}: {after.warning}")


def _too_many_failures(stage: Stage, result: StageResult, settings: RunSettings) -> str | None:
    """Why the stage failed as many matches as the run's settings allow, as `result` says, or None if it didn't."""
    if not stage.limit_failures:
        return None
    if result.failed_in_a_row >= settings.render_failures_in_a_row:
        failed = f"{result.failed_in_a_row} matches in a row"
    elif len(result.failed) >= settings.render_failures_in_run:
        failed = f"{len(result.failed)} matches in this run"
    else:
        return None
    return (f"the {stage.step.name} failed {failed}. Something other than the matches may be at fault: see each "
            "one's error in the summary.")


def _add_failed(result: StageResult, match: MatchProgress) -> MatchNote:
    failed = MatchNote(match.ballchasing_id, result.stage.step.name, match.error or "No reason was stored.")
    result.failed.append(failed)
    return failed


def recount_unprocessed(uploads: StageResult, run: Run) -> None:
    """Move each video the upload stage put on YouTube that YouTube then could not process, which the uploader set to
    failed, from the stage's matches done to its failed ones. It no longer counts toward the run's videos."""
    progress = with_db(run.open_matches,
                       lambda matches: [(match_id, matches.progress(match_id)) for match_id in uploads.done_ids])
    for match_id, match in progress:
        if match.status == MatchStatus.FAILED:
            uploads.done_ids.remove(match_id)
            failed = _add_failed(uploads, match)
            run.log.warning("Failed: %s: %s. Another video takes its place.", failed.ballchasing_id, failed.reason)


def check_processing(uploader: Step, run: Run) -> None:
    """If videos wait on YouTube's processing and none waits to be uploaded, run the uploader once more. It marks
    uploaded the videos YouTube finished processing, so the cleaner deletes their files, and has nothing to upload.

    A temporary failure is tried again after a wait, and a YouTube limit pauses uploads for the run. Raises
    RunStopped if it fails otherwise and none of those videos changed. It also fails when YouTube could not process a
    video, which it marks failed: that is the video's fault, and the run goes on.
    """
    def processing(matches: MatchRepository) -> int:
        return 0 if matches.next_upload() else len(matches.processing_uploads())

    before = with_db(run.open_matches, processing)
    if not before:
        return
    result = run_job(uploader, run)
    if result.exit_code == JobExit.YOUTUBE_LIMIT:
        run.pause_uploads(result)
    elif result.exit_code != 0 and with_db(run.open_matches, processing) == before:
        raise stopped(uploader, result)


def failed_matches(run: Run) -> list[str]:
    """Each match that failed in the run, with the job that failed it and why."""
    return [f"Failed in the {match.job}: {match.ballchasing_id}: {match.reason}"
            for result in run.results for match in result.failed]


def log_summary(run: Run) -> None:
    """Each stage's count of matches done, failed and set aside, then every failed match with its error, every match
    set aside with why, every warning, and why uploads were paused."""
    if not run.results and not run.uploads_paused:
        return
    run.log.info("Summary:")
    for result in run.results:
        failed = f", {len(result.failed)} failed" if result.failed else ""
        waiting = f", {len(result.waiting)} waiting for you" if result.waiting else ""
        run.log.info("  %s: %d%s%s.", result.stage.done, result.done, failed, waiting)
    for failed in failed_matches(run):
        run.log.info("  %s", failed)
    for result in run.results:
        for match in result.waiting:
            run.log.info("  Waiting for you: %s: %s", match.ballchasing_id, match.reason)
    for result in run.results:
        for match in result.warned:
            run.log.info("  Warning for %s: %s", match.ballchasing_id, match.reason)
    if run.uploads_paused:
        run.log.info("  Uploads paused: %s", run.uploads_paused)
