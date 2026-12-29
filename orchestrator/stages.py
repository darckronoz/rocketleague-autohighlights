"""The pipeline's stages: each runs one job until a batch of videos got through it. The downloader and the renderer
handle one match per run, and the other jobs one video.

The orchestrator can't tell a job which one to take: each job takes the first one in line for it. The orchestrator
reads it from the DB before the run and again after it, and the change tells it how the run went. A run that leaves it
as it was says with its exit code (a JobExit) what kind of failure it hit, which tells the orchestrator what to do.
"""

import logging
import os
import time
from collections.abc import Callable, Collection, Iterable, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import ClassVar, Protocol

import psycopg

from autohighlights_common.database import Database
from autohighlights_common.highlights import HighlightRepository
from autohighlights_common.jobs import JobExit, counted
from autohighlights_common.matches import MatchProgress, MatchStatus
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import TopSettings
from autohighlights_common.tops import TopRepository
from autohighlights_common.videos import VideoProgress, VideoQueue, VideoRef

import popups
from popups import Answer, Ask, Buttons, Tell
from settings import RunSettings
from status import Progress
from steps import RunStep, RunStopped, Step, StepResult, run_step, start_step, stopped

OpenMatches = Callable[[], MatchRepository]
OpenShorts = Callable[[], HighlightRepository]
OpenTops = Callable[[], TopRepository]
# What the jobs have written about what they take.
ItemProgress = MatchProgress | VideoProgress


@dataclass(frozen=True)
class Item:
    """What a job takes in one run: a match of `video`, or the whole `video`."""

    id: int
    video: VideoRef
    # What the log calls it.
    name: str


class Queue(Protocol):
    """What waits for a job, which takes the first one in line."""

    # What the job takes: "match" or "video".
    noun: ClassVar[str]

    def count(self, matches: MatchRepository, videos: Collection[int] | None = None) -> int:
        """How many wait: all of them, or those of `videos`."""

    def next(self, matches: MatchRepository) -> Item | None:
        """The one the job takes next, or None if none waits."""

    def progress(self, matches: MatchRepository, item_id: int) -> ItemProgress:
        """What the jobs have written about the one with this ID."""


@dataclass(frozen=True)
class MatchesIn:
    """The matches in `status`, whose video is neither incomplete nor waiting for the user."""

    noun: ClassVar[str] = "match"
    status: MatchStatus

    def count(self, matches: MatchRepository, videos: Collection[int] | None = None) -> int:
        return matches.count_matches(self.status, videos)

    def next(self, matches: MatchRepository) -> Item | None:
        match = matches.next_match(self.status)
        if match is None:
            return None
        video = matches.video_progress(match.video_id)
        return Item(match.id, video, f"{match.ballchasing_id} of video {video.label}")

    def progress(self, matches: MatchRepository, item_id: int) -> ItemProgress:
        return matches.match_progress(item_id)


@dataclass(frozen=True)
class VideosIn:
    """The videos in `queue`."""

    noun: ClassVar[str] = "video"
    queue: VideoQueue

    def count(self, matches: MatchRepository, videos: Collection[int] | None = None) -> int:
        return matches.count_videos(self.queue, videos)

    def next(self, matches: MatchRepository) -> Item | None:
        video_id = matches.next_video(self.queue)
        if video_id is None:
            return None
        video = matches.video_progress(video_id)
        return Item(video_id, video, video.label)

    def progress(self, matches: MatchRepository, item_id: int) -> ItemProgress:
        return matches.video_progress(item_id)


@dataclass(frozen=True)
class Stage:
    """A job that takes one match or video per run from its queue. Its step's description says what a run does, as in
    "Rendering", and `done` what it did, as in "Rendered". With `limit_failures`, the stage ends once it failed as many
    matches as the run's settings allow, in a row or in the run, and the run stops once the batch is done: past that,
    something other than the matches is likely at fault, such as the setup, even though the job failed each match.
    Only the render stage has it, so the settings name the renderer."""

    step: Step
    done: str
    queue: Queue
    limit_failures: bool = False


@dataclass(frozen=True)
class Note:
    """A match or video a job failed or set aside, or finished with a warning, and why."""

    name: str
    job: str
    reason: str


@dataclass
class StageResult:
    """What a stage did in the run, over all its batches."""

    stage: Stage
    # The IDs of the matches or videos that got through it.
    done_ids: list[int] = field(default_factory=list)
    failed: list[Note] = field(default_factory=list)
    # The videos set aside until the user answers: the stage ended at that one.
    waiting: list[Note] = field(default_factory=list)
    # Done, with a problem that didn't stop them, such as a thumbnail YouTube refused.
    warned: list[Note] = field(default_factory=list)
    # How many it failed since the last one that got through it.
    failed_in_a_row: int = 0

    @property
    def done(self) -> int:
        return len(self.done_ids)

    @property
    def handled(self) -> int:
        """How many got through the stage, done or failed."""
        return self.done + len(self.failed)


@dataclass
class ShortsResult:
    """What the run did with the shorts, apart from the stages: they never count as videos."""

    # The last short picked before the run, once the run looked for shorts: those after it are the run's own.
    last_id: int | None = None
    # The earlier shorts the run counts too: those YouTube was processing when it started, and those it packaged or
    # uploaded, or that failed then.
    handled: list[int] = field(default_factory=list)
    # The shorts that couldn't be packaged or uploaded for a reason that isn't their fault, and why, by their ID. The
    # run doesn't try them again.
    set_aside: dict[int, str] = field(default_factory=dict)
    # Whether a short's upload used up its retries, as when YouTube can't be reached. The others then wait for the next
    # video's upload, which shows that YouTube answers again.
    uploads_stopped: bool = False


@dataclass
class TopsResult:
    """What the run did with the tops, apart from the stages. Those it put on YouTube count as videos."""

    # Whether the run looked at the tops at all.
    looked: bool = False
    # The number of each top the run put on YouTube that YouTube didn't fail to process, by ID.
    made: dict[int, int] = field(default_factory=dict)
    # The IDs of the tops YouTube was processing at some point of the run.
    followed: set[int] = field(default_factory=set)
    failed: list[Note] = field(default_factory=list)
    # Why the run makes no more tops, once it left one for the next run.
    set_aside: str | None = None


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
    open_shorts: OpenShorts = HighlightRepository.from_env
    # Whether shorts.enabled is on, set with the settings.
    shorts_enabled: bool = False
    open_tops: OpenTops = TopRepository.from_env
    # The settings of the tops, set with the others.
    top: TopSettings = field(init=False)
    results: list[StageResult] = field(default_factory=list)
    shorts: ShortsResult = field(default_factory=ShortsResult)
    tops: TopsResult = field(default_factory=TopsResult)
    # What the user needs to know once the run ends, for the pop-up at the end.
    notices: list[str] = field(default_factory=list)
    # Why nothing more can go up for now, once YouTube or the uploader's own limit says so. Then the run uploads nothing
    # more.
    uploads_paused: str | None = None
    # Why the scraper has no more videos, once it found fewer than asked for. Then the run asks it for no new ones.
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
        """Stop uploading for the rest of the run, as no more can go up for now, as `result` says."""
        self.uploads_paused = result.last_line or "YouTube refused more uploads for now."
        self.log.warning("Uploads paused for this run: %s The next run uploads what is left.", self.uploads_paused)
        self.notices.append(f"Uploads paused: {self.uploads_paused} The next run uploads what is left.")


def with_db[R: Database, T](open_repository: Callable[[], R], query: Callable[[R], T]) -> T:
    """Run `query` on a connection of its own. No connection is held while a job runs, which can take many minutes."""
    try:
        with open_repository() as repository:
            return query(repository)
    except (psycopg.Error, LookupError) as error:
        raise RunStopped(f"DB error: {error}") from error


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
    """Run a job that doesn't take one match or video, such as the scraper, and run it again after a wait each time it
    fails with a temporary error. Returns how its last run ended. Raises RunStopped once the retries are used up."""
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


def run_stage(stage: Stage, batch: Collection[int], result: StageResult, run: Run,
              after_each: Callable[[], None] | None = None) -> None:
    """Run the stage's job, one match or video at a time, until none of the videos whose IDs are in `batch` waits for
    it. One it failed doesn't wait any more, and the stage goes on with the next one. After a failed render attempt,
    the match still waits: the renderer takes it again, and fails it on its last attempt. Once the stage failed more
    matches than its failure limit allows, it ends, and `run.halted` says why.

    A run that leaves what it took as it was and exits with JobExit.TEMPORARY is tried again after a wait, until the
    retries are used up. One that exits with JobExit.NEEDS_USER asks the user what to do: try again, or set the video
    aside until they can fix it, which ends the stage. One that exits with JobExit.YOUTUBE_LIMIT pauses uploads for
    the run, which ends the stage. Any other such run raises RunStopped: then the fault is the setup's, not the
    match's or the video's, and the next one would fail too.

    `after_each`, if given, runs after each one that got through the stage, and ends the stage if it paused uploads.

    Updates `result` as it goes, so a run that stops still reports what the stage did.
    """
    start, retry = result.handled, 0
    noun = stage.queue.noun
    while taken := with_db(run.open_matches, lambda matches: _take(stage.queue, batch, matches)):
        item, before, waiting = taken
        number = result.handled - start + 1
        description = f"{stage.step.description} {noun} {number} of {number - 1 + waiting}: {item.name}"
        outcome = start_step(replace(stage.step, description=description), run.log, run.execute)
        after = with_db(run.open_matches, lambda matches: stage.queue.progress(matches, item.id))

        if after != before:
            retry = 0
            _count(stage, item, before, after, result, run)
            if halted := _too_many_failures(stage, result, run.settings):
                run.halted = halted
                run.log.warning("The %s stage ends here, and the run stops once the batch is done: %s",
                                stage.step.name, halted)
                break
            if after_each and not after.failed:
                after_each()
                if run.uploads_paused:
                    break
        elif outcome.exit_code == JobExit.TEMPORARY:
            retry += 1
            wait_to_retry(retry, stage.step, outcome, run)
        elif outcome.exit_code == JobExit.NEEDS_USER:
            retry = 0
            if not _user_fixed(stage, item, outcome, result, run):
                break
        elif outcome.exit_code == JobExit.YOUTUBE_LIMIT:
            run.pause_uploads(outcome)
            break
        else:
            raise RunStopped(f"{stage.step.name} exited with code {outcome.exit_code} and {noun} {item.name} is still "
                             f"{after.status}{outcome.reason()}")


def _take(queue: Queue, batch: Collection[int], matches: MatchRepository) -> tuple[Item, ItemProgress, int] | None:
    """What the job takes next, how far it is, and how many of the batch wait for the job, or None once none does. The
    job may take one of another video, if that video is ahead in line: the stage still gets to those of the batch."""
    waiting = queue.count(matches, batch)
    item = queue.next(matches) if waiting else None
    return item and (item, queue.progress(matches, item.id), waiting)


def ask_to_fix(job: str, what: str, outcome: StepResult, try_again: str, go_on: str, run: Run) -> str | None:
    """Ask the user to fix what the job needs for `what`, as `outcome` says. `try_again` and `go_on` tell them what
    those two answers do. Returns None if they fixed it, else why the run goes on without: "you chose", or that nobody
    answered in time. Raises RunStopped if they choose to stop the run."""
    reason = outcome.last_line or "It printed no reason."
    timeout = run.settings.answer_timeout
    run.log.warning("The %s needs you for %s. Asking you what to do.", job, what)
    answer = run.ask(
        f"The {job} needs you for {what}:\n\n{reason}\n\n"
        "Fix it, then choose:\n"
        f"Try Again: {try_again}\n"
        f"Continue: {go_on}\n"
        "Cancel: stop the run.\n\n"
        f"Without an answer within {describe_wait(timeout)}, it works as Continue.",
        Buttons.CANCEL_TRY_CONTINUE,
        timeout,
    )
    if answer == Answer.TRY_AGAIN:
        run.log.info("Trying %s again, as you chose.", what)
        return None
    if answer == Answer.CANCEL:
        raise RunStopped(f"you chose to stop it when the {job} needed you for {what}: {reason}")
    return "you chose" if answer == Answer.CONTINUE else f"nobody answered within {describe_wait(timeout)}"


def _user_fixed(stage: Stage, item: Item, outcome: StepResult, result: StageResult, run: Run) -> bool:
    """Ask the user to fix what the job needs for the match. Returns True if they did, to run the job on it again.
    Sets its video aside until they answer if they choose to go on without it, or don't answer in time. Raises
    RunStopped if they choose to stop the run."""
    job, reason = stage.step.name, outcome.last_line or "It printed no reason."
    why = ask_to_fix(job, f"{stage.queue.noun} {item.name}", outcome, "render this match again from the start.",
                     "set its video aside, leave the other renders for the next run, and go on with the run. The next "
                     "run asks you about this video.", run)
    if why is None:
        return True

    with_db(run.open_matches, lambda matches: matches.wait_for_user(item.video.id, reason))
    result.waiting.append(Note(f"video {item.video.label}", job, reason))
    run.log.warning("Waiting for you: video %s, as %s. The %s stage ends here: the other matches wait for the next "
                    "run.", item.video.label, why, job)
    run.notices.append(f"Video {item.video.label} waits for you: {reason} The next run asks you about it.")
    return False


def _count(stage: Stage, item: Item, before: ItemProgress, after: ItemProgress, result: StageResult, run: Run) -> None:
    """Count what the job did to the match or video, which changed."""
    if after.failed:
        failed = _add_failed(result, item.name, after)
        result.failed_in_a_row += 1
        run.log.warning("Failed: %s: %s", failed.name, failed.reason)
    elif after.render_attempts > before.render_attempts:
        run.log.warning("Trying %s again: its render attempt %d failed.", item.name, after.render_attempts)
    else:
        result.done_ids.append(item.id)
        result.failed_in_a_row = 0
        run.log.info("%s: %s.", stage.done, item.name)
        if after.warning and after.warning != before.warning:
            what = f"{stage.queue.noun} {item.name}"
            result.warned.append(Note(what, stage.step.name, after.warning))
            run.log.warning("Warning for %s: %s", what, after.warning)
            run.notices.append(f"Warning for {what}: {after.warning}")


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


def _add_failed(result: StageResult, name: str, progress: ItemProgress) -> Note:
    failed = Note(name, result.stage.step.name, progress.error or "No reason was stored.")
    result.failed.append(failed)
    return failed


def recount_unprocessed(uploads: StageResult, run: Run) -> None:
    """Move each video the upload stage put on YouTube that YouTube then could not process, which the uploader set to
    failed, from the stage's videos done to its failed ones. It no longer counts toward the run's videos."""
    progress = with_db(run.open_matches, lambda matches: [matches.video_progress(each) for each in uploads.done_ids])
    for video in progress:
        if video.failed:
            uploads.done_ids.remove(video.id)
            failed = _add_failed(uploads, video.label, video)
            run.log.warning("Failed: %s: %s. Another video takes its place.", failed.name, failed.reason)


def check_processing(uploader: Step, run: Run) -> None:
    """If videos, shorts or tops wait on YouTube's processing and no video waits to be uploaded, run the uploader once
    more. It marks uploaded those YouTube finished processing, so the cleaner deletes the files of the videos and the
    tops, and has nothing to upload.

    A temporary failure is tried again after a wait, and a YouTube limit pauses uploads for the run. Raises RunStopped
    if it fails otherwise and none of them changed, unless only shorts and tops wait: those never stop the run, which
    tells the user. It also fails when YouTube could not process one, which it marks failed: that is the video's fault,
    and the run goes on.
    """
    before = _processing(run)
    if not any(before.values()):
        return
    try:
        result = run_job(uploader, run)
        if result.exit_code == JobExit.YOUTUBE_LIMIT:
            run.pause_uploads(result)
        elif result.exit_code != 0 and _processing(run) == before:
            raise stopped(uploader, result)
    except RunStopped as error:
        if before["videos"]:
            raise
        waiting = " and ".join(kind for kind, count in before.items() if count)
        list_problems("Warning", [f"Could not check which {waiting} YouTube finished processing: {error}"], run)


def _processing(run: Run) -> dict[str, int]:
    """How many videos, tops and, with shorts on, shorts wait on YouTube's processing. None if a video waits to be
    uploaded: the uploader checks them all when it uploads it."""
    videos = with_db(run.open_matches,
                     lambda matches: None if matches.next_upload() else len(matches.processing_uploads()))
    if videos is None:
        return {}
    shorts = with_db(run.open_shorts, lambda shorts: len(shorts.processing_uploads())) if run.shorts_enabled else 0
    return {"videos": videos, "shorts": shorts,
            "tops": with_db(run.open_tops, lambda tops: len(tops.processing_uploads()))}


def failures(run: Run) -> list[str]:
    """Each match, video or top that failed in the run, with the job that failed it and why."""
    failed = [*(note for result in run.results for note in result.failed), *run.tops.failed]
    return [f"Failed in the {note.job}: {note.name}: {note.reason}" for note in failed]


def log_summary(run: Run) -> None:
    """Each stage's count of matches or videos done, failed and set aside, then every failed one with its error, every
    video set aside with why, every warning, and why uploads were paused."""
    if not run.results and not run.uploads_paused and not run.tops.failed:
        return
    run.log.info("Summary:")
    for result in run.results:
        noun = result.stage.queue.noun
        done = counted(result.done, noun, f"{noun}es" if noun == "match" else None)
        failed = f", {len(result.failed)} failed" if result.failed else ""
        waiting = f", {counted(len(result.waiting), 'video')} waiting for you" if result.waiting else ""
        run.log.info("  %s: %s%s%s.", result.stage.done, done, failed, waiting)
    for failed in failures(run):
        run.log.info("  %s", failed)
    for result in run.results:
        for note in result.waiting:
            run.log.info("  Waiting for you: %s: %s", note.name, note.reason)
    for result in run.results:
        for note in result.warned:
            run.log.info("  Warning for %s: %s", note.name, note.reason)
    if run.uploads_paused:
        run.log.info("  Uploads paused: %s", run.uploads_paused)
