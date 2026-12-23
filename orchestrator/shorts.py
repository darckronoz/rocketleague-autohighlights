"""The shorts of a run, which are counted apart from its videos. The editor makes them before each full video, and here
the metadata job gives each one its text and its package. A short that can't be packaged never stops the run, and
neither the uploads nor what became of its video matter."""

from collections import Counter
from collections.abc import Collection
from dataclasses import replace

from autohighlights_common.highlights import HighlightRepository, ShortProgress, ShortQueue, ShortState
from autohighlights_common.jobs import JobExit

from stages import Run, wait_to_retry, with_db
from steps import RunStopped, Step, job_step, start_step

# The names of the steps that run a job for the shorts only, and the job and the script each one runs.
SHORTS = "shorts"
SHORTS_METADATA = "shorts_metadata"
SCRIPTS = {SHORTS: ("editor", "edit_video.py"), SHORTS_METADATA: ("metadata", "create_metadata.py")}
# How the summary says what a short waits for.
WAITING = {ShortState.PENDING_RENDER: "waiting to be made", ShortState.RENDERED: "waiting for its package"}


def shorts_step(name: str, description: str, *args: str, **env: str) -> Step:
    """One run of the job of the step `name`, for the shorts only, with `args` added to its command line."""
    job, script = SCRIPTS[name]
    return replace(job_step(job, description, "python", script, "--shorts-only", *args, **env), name=name)


def package_step(short: ShortProgress, number: int, total: int, skip: Collection[int]) -> Step:
    """One run of the metadata job that packages `short`, the oldest rendered one but for those in `skip`."""
    return shorts_step(SHORTS_METADATA, f"Packaging short {number} of {total}: {short.key}",
                       SKIP_SHORTS=",".join(map(str, sorted(skip))))


def _next(shorts: HighlightRepository, skip: Collection[int]) -> tuple[ShortProgress, int] | None:
    """The short the metadata job takes next, but for those in `skip`, and how many wait, or None if none does."""
    short = shorts.next_short(ShortQueue.PACKAGE, skip)
    return short and (short, shorts.count_shorts(ShortQueue.PACKAGE, skip))


def package_shorts(run: Run) -> None:
    """With shorts on, run the metadata job on every rendered short, one at a time, whichever run made it.

    A run of the job that leaves its short as it was and exits with JobExit.TEMPORARY is tried again after a wait. Once
    the retries are used up, or at once with any other exit code, the short is set aside for the rest of the run, and
    the job goes on with the next one."""
    if not run.shorts_enabled:
        return
    result = run.shorts
    if result.last_id is None:
        result.last_id = with_db(run.open_shorts, lambda shorts: shorts.last_short_id())
    number, retry = 1, 0
    while taken := with_db(run.open_shorts, lambda shorts: _next(shorts, result.set_aside)):
        short, waiting = taken
        step = package_step(short, number, number - 1 + waiting, result.set_aside)
        outcome = start_step(step, run.log, run.execute)
        after = with_db(run.open_shorts, lambda shorts: shorts.short_progress(short.id))
        if after.state == ShortState.RENDERED:
            if outcome.exit_code == JobExit.TEMPORARY and retry < len(run.settings.retry_waits):
                retry += 1
                wait_to_retry(retry, step, outcome, run)
                continue
            result.set_aside[short.id] = outcome.last_line or "The metadata job printed no reason."
            run.log.warning("Set short %s aside for this run%s", short.key, outcome.reason())
        else:
            result.handled.append(short.id)
            if after.state == ShortState.FAILED:
                run.log.warning("Failed: short %s: %s", short.key, after.error)
            else:
                run.log.info("Packaged: short %s.", short.key)
        number, retry = number + 1, 0


def summarize_shorts(run: Run) -> None:
    """Log how many of the shorts the run picked or packaged are in each state, then each one that failed or was set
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
    return WAITING.get(short.state, short.state)


def _tell(run: Run, problem: str) -> None:
    run.log.info("  %s", problem)
    run.notices.append(problem)
