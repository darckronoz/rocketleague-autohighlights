"""The shorts of a run, which are counted apart from its videos. The editor makes them before each full video. Here the
metadata job gives each one its text and its package, whatever became of its video, and the uploader puts each one on
YouTube after its video. A short that can't be packaged or uploaded never stops the run."""

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, replace

from autohighlights_common.highlights import HighlightRepository, ShortProgress, ShortQueue, ShortState
from autohighlights_common.jobs import SKIP_SHORTS_ENV, JobExit

from stages import Run, wait_to_retry, with_db
from steps import RunStopped, Step, job_step, start_step

# The names of the steps that run a job for the shorts only, and the job and the script each one runs.
SHORTS = "shorts"
SHORTS_METADATA = "shorts_metadata"
SHORTS_UPLOAD = "shorts_upload"
SCRIPTS = {SHORTS: ("editor", "edit_video.py"), SHORTS_METADATA: ("metadata", "create_metadata.py"),
           SHORTS_UPLOAD: ("uploader", "upload_video.py")}
# How the summary calls the shorts in these states.
OUTCOMES = {
    ShortState.PENDING_RENDER: "waiting to be made",
    ShortState.RENDERED: "waiting for its package",
    ShortState.READY: "waiting for its upload",
    ShortState.PROCESSING: "on YouTube, which is processing it",
}


@dataclass(frozen=True)
class ShortsJob:
    """A job that takes one short per run from its queue. The log says what a run does, as in "Packaging", and what it
    did, as in "Packaged"."""

    step: str
    queue: ShortQueue
    doing: str
    done: str


PACKAGE = ShortsJob(SHORTS_METADATA, ShortQueue.PACKAGE, "Packaging", "Packaged")
UPLOAD = ShortsJob(SHORTS_UPLOAD, ShortQueue.UPLOAD, "Uploading", "Uploaded")


def shorts_step(name: str, description: str, *args: str, **env: str) -> Step:
    """One run of the job of the step `name`, for the shorts only, with `args` added to its command line."""
    job, script = SCRIPTS[name]
    return replace(job_step(job, description, "python", script, "--shorts-only", *args, **env), name=name)


def package_shorts(run: Run) -> None:
    """With shorts on, run the metadata job on every rendered short, whichever run made it."""
    if run.shorts_enabled:
        _run_job(PACKAGE, run)


def upload_shorts(run: Run) -> None:
    """With shorts on, upload every ready short whose video is on YouTube or never will be, whichever run made it, the
    oldest first, until YouTube takes no more for now.

    Once a short used up its retries, the others wait for `upload_shorts_after_video`: YouTube most likely can't be
    reached, and each of them would wait as long."""
    if run.shorts_enabled and not run.uploads_paused and not run.shorts.uploads_stopped:
        _run_job(UPLOAD, run)


def upload_shorts_after_video(run: Run) -> None:
    """`upload_shorts` once a video is on YouTube, which shows that YouTube can be reached."""
    run.shorts.uploads_stopped = False
    upload_shorts(run)


def _run_job(job: ShortsJob, run: Run) -> None:
    """Run the job on each short in its queue, one at a time.

    A run of the job that leaves its short as it was and exits with JobExit.TEMPORARY is tried again after a wait. Once
    the retries are used up, or at once with any other exit code, the short is set aside for the rest of the run, and
    the job goes on with the next one. The uploads stop there once the retries are used up, and JobExit.YOUTUBE_LIMIT
    pauses them for the run, without setting the short aside."""
    result = run.shorts
    if result.last_id is None:
        result.last_id, processing = with_db(
            run.open_shorts, lambda shorts: (shorts.last_short_id(), shorts.processing_uploads()))
        result.handled.extend(short.id for short in processing)
    number, retry = 1, 0
    while taken := with_db(run.open_shorts, lambda shorts: _next(shorts, job.queue, result.set_aside)):
        short, waiting = taken
        step = shorts_step(job.step, f"{job.doing} short {number} of {number - 1 + waiting}: {short.key}",
                           **{SKIP_SHORTS_ENV: ",".join(map(str, sorted(result.set_aside)))})
        outcome = start_step(step, run.log, run.execute)
        after = with_db(run.open_shorts, lambda shorts: shorts.short_progress(short.id))
        if after.state == short.state:
            if outcome.exit_code == JobExit.YOUTUBE_LIMIT:
                run.pause_uploads(outcome)
                return
            temporary = outcome.exit_code == JobExit.TEMPORARY
            if temporary and retry < len(run.settings.retry_waits):
                retry += 1
                wait_to_retry(retry, step, outcome, run)
                continue
            result.set_aside[short.id] = outcome.last_line or f"The {SCRIPTS[job.step][0]} job printed no reason."
            run.log.warning("Set short %s aside for this run%s", short.key, outcome.reason())
            if temporary and job is UPLOAD:
                result.uploads_stopped = True
                run.log.warning("The other shorts wait until the next video is on YouTube, or for the next run.")
                return
        else:
            result.handled.append(short.id)
            if after.state == ShortState.FAILED:
                run.log.warning("Failed: short %s: %s", short.key, after.error)
            else:
                run.log.info("%s: short %s.", job.done, short.key)
        number, retry = number + 1, 0


def _next(shorts: HighlightRepository, queue: ShortQueue,
          skip: Collection[int]) -> tuple[ShortProgress, int] | None:
    """The short the job of `queue` takes next, but for those in `skip`, and how many wait, or None if none does."""
    short = shorts.next_short(queue, skip)
    return short and (short, shorts.count_shorts(queue, skip))


def summarize_shorts(run: Run) -> None:
    """Log how many of the shorts the run picked, packaged or uploaded are in each state, then each one that failed or was set
    aside with why, which the user is also told. A DB that can't be read is logged, and changes nothing else."""
    result = run.shorts
    if result.last_id is None:
        return
    try:
        shorts = with_db(run.open_shorts,
                         lambda shorts: shorts.shorts_after(result.last_id, [*result.handled, *result.set_aside]))
    except RunStopped as error:
        run.log.warning("Could not count the shorts of this run: %s", error)
        return
    if not shorts:
        return
    counts = Counter(_outcome(short, result.set_aside) for short in shorts)
    run.log.info("Shorts: %s.", ", ".join(f"{count} {outcome}" for outcome, count in counts.most_common()))
    for short in shorts:
        if short.state == ShortState.FAILED:
            _tell(run, f"Short {short.key} failed at the {short.failed_stage} stage: {short.error}")
        elif short.id in result.set_aside:
            _tell(run, f"Short {short.key} was set aside. The next run tries it again: {result.set_aside[short.id]}")


def _outcome(short: ShortProgress, set_aside: Collection[int]) -> str:
    """What the summary counts the short as."""
    if short.id in set_aside:
        return "set aside"
    if short.state == ShortState.SKIPPED:
        return f"skipped ({short.skip_reason.replace('_', ' ')})"
    return OUTCOMES.get(short.state, short.state)


def _tell(run: Run, problem: str) -> None:
    run.log.info("  %s", problem)
    run.notices.append(problem)
