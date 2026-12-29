"""Run the pipeline until the videos asked for are on YouTube: make sure Docker runs, start the DB and apply its
migrations, and make sure every job is ready, which is all --check does. Then clean the files that are no longer
needed, and ask about the videos waiting for the user. Then, batch after batch, take the videos in progress, find the
replays of new ones to fill the batch, take it through each job, from download to upload, and clean again.

For developers, --job runs one job once, with the settings of settings.toml, after the same start as a run.

For the UI, --result FILE writes how it ended to FILE.

Runs with Windows Python on the PC that runs the jobs, so it can also start the renderer, which drives the game and OBS.
"""

import argparse
import logging
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NoReturn

import psycopg
from dotenv import dotenv_values, load_dotenv

import popups
from autohighlights_common.jobs import counted, parse_count, use_published_db
from autohighlights_common.matches import MatchStatus
from autohighlights_common.videos import VideoQueue

from popups import Answer, Buttons
from readiness import CHECK, CHECKS, check_docker, check_ready, run_checks, start_llm
from settings import (
    ENV_FILE,
    Settings,
    SettingsError,
    check_settings,
    job_environment,
    logs_folder,
    moved_keys,
    read_settings_file,
)
from shorts import (
    SHORTS,
    SHORTS_METADATA,
    SHORTS_UPLOAD,
    package_shorts,
    shorts_step,
    summarize_shorts,
    upload_shorts,
    upload_shorts_after_video,
)
from stages import (
    MatchesIn,
    Run,
    Stage,
    StageResult,
    VideosIn,
    check_processing,
    describe_wait,
    failures,
    list_problems,
    log_summary,
    recount_unprocessed,
    run_or_stop,
    run_stage,
    with_db,
)
from status import Mode, Progress, RunResult, status_file, write_result
from steps import RunStopped, Step, compose_step, job_step, renderer_step, run_step, run_steps, start_step, stopped
from tops import (
    TOP,
    TOP_EDIT,
    TOP_METADATA,
    TOP_RECORD,
    TOP_UPLOAD,
    follow_tops,
    log_goals_waiting,
    make_top,
    recount_tops,
    summarize_tops,
    top_step,
)

LOG_FORMAT = "%(asctime)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
INTERRUPTED_EXIT_CODE = 130
# Held while a run lasts: two runs at once would drive OBS and the game together, and take each other's matches.
RUN_LOCK = "orchestrator"
# The most videos waiting for the user that the question at the start of a run lists, so it fits on the screen.
WAITING_LISTED = 10

START = (
    compose_step("db", "Starting the DB", "db", "up", "--detach", "--wait", "db"),
    compose_step("migrate", "Applying the DB migrations", "db", "run", "--rm", "-T", "migrate"),
)
# The job that asks the LLM.
METADATA = "metadata"
UPLOAD = Stage(job_step("uploader", "Uploading"), "Uploaded", VideosIn(VideoQueue.UPLOAD))
STAGES = (
    Stage(job_step("downloader", "Downloading"), "Downloaded", MatchesIn(MatchStatus.READY)),
    Stage(renderer_step("Rendering"), "Rendered", MatchesIn(MatchStatus.DOWNLOADED), limit_failures=True),
    Stage(job_step("editor", "Editing"), "Edited", VideosIn(VideoQueue.EDIT)),
    Stage(job_step(METADATA, "Making the thumbnail and title for"), "Thumbnail and title made",
          VideosIn(VideoQueue.METADATA)),
    UPLOAD,
)
PROCESSING_CHECK = job_step("uploader", "Checking which uploads YouTube finished processing")
CLEAN = job_step("cleaner", "Cleaning the files that are no longer needed")
SCRAPER = "scraper"
# The step of one run of each job for --job, as the pipeline runs it, and of its check. The scraper's takes --count.
# The shorts' three do only a job's part of the shorts: in a run, the edit stage makes the shorts. The tops' four each
# do a part of the next "Top 20 goals" video: --job top does them all.
JOB_STEPS = {
    stage.step.name: replace(stage.step, description=f"{stage.step.description} the next {stage.queue.noun}")
    for stage in STAGES
} | {
    CLEAN.name: CLEAN,
    SHORTS: shorts_step(SHORTS, "Making the shorts of the next video"),
    SHORTS_METADATA: shorts_step(SHORTS_METADATA, "Packaging the next short"),
    SHORTS_UPLOAD: shorts_step(SHORTS_UPLOAD, "Uploading the next short"),
    TOP_RECORD: top_step(TOP_RECORD, "Recording the clips of the next top"),
    TOP_EDIT: top_step(TOP_EDIT, "Editing the top in progress"),
    TOP_METADATA: top_step(TOP_METADATA, "Making the thumbnail and title for the top in progress"),
    TOP_UPLOAD: top_step(TOP_UPLOAD, "Uploading the top in progress"),
}
TOP_CHECKS = {
    TOP_RECORD: top_step(TOP_RECORD, "Checking the renderer for the tops", CHECK),
    TOP_EDIT: top_step(TOP_EDIT, "Checking the editor for the tops", CHECK),
    TOP_METADATA: top_step(TOP_METADATA, "Checking the metadata job for the tops", CHECK),
    TOP_UPLOAD: top_step(TOP_UPLOAD, "Checking the uploader for the tops", CHECK),
}
JOB_CHECKS = {step.name: step for step in CHECKS} | {
    SHORTS: shorts_step(SHORTS, "Checking the editor for the shorts only", CHECK),
    SHORTS_METADATA: shorts_step(SHORTS_METADATA, "Checking the metadata job for the shorts only", CHECK),
    SHORTS_UPLOAD: shorts_step(SHORTS_UPLOAD, "Checking the uploader for the shorts only", CHECK),
} | TOP_CHECKS
JOBS = (*JOB_CHECKS, TOP)


def scrape_step(count: int) -> Step:
    """One run of the scraper that finds the replays of up to `count` videos."""
    return job_step("scraper", f"Finding the replays of {counted(count, 'video')}", SCRAPE_COUNT=str(count))


def run_settings(raw: Mapping[str, Any], videos_argument: str | None,
                 dotenv_keys: Collection[str] = ()) -> tuple[Settings, int]:
    """The settings as read from settings.toml, checked, and how many videos the run is to put on YouTube: the
    --videos argument if given, else run.video_count. Raises SettingsError with every problem found in both, and with
    each of `dotenv_keys`, the .env file's keys, that settings.toml replaced."""
    problems = moved_keys(dotenv_keys)
    try:
        settings = check_settings(raw)
    except SettingsError as error:
        problems.extend(error.problems)
    videos = None
    if videos_argument is not None:
        try:
            videos = parse_count("--videos", videos_argument)
        except ValueError as error:
            problems.append(str(error))
    if problems:
        raise SettingsError(*problems)
    return settings, videos or settings.run.video_count


def log_file(folder: Path, day: date) -> Path:
    return folder / f"orchestrator-{day:%Y-%m-%d}.log"


@contextmanager
def open_log(folder: Path, day: date) -> Iterator[logging.Logger]:
    """A logger that prints to stdout and appends to the day's log file in `folder`, until the block exits."""
    folder.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("orchestrator")
    log.setLevel(logging.INFO)
    log.propagate = False
    formatter = logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT)
    handlers = [logging.StreamHandler(sys.stdout), logging.FileHandler(log_file(folder, day), encoding="utf-8")]
    for handler in handlers:
        handler.setFormatter(formatter)
        log.addHandler(handler)
    try:
        yield log
    finally:
        for handler in handlers:
            log.removeHandler(handler)
            handler.close()


def clean_up(run: Run) -> None:
    """Mark uploaded the videos, shorts and tops YouTube finished processing, unless uploads are paused, and stop
    counting the videos and tops it could not process. Then delete the files that are no longer needed. Raises
    RunStopped if a step fails."""
    follow_tops(run)
    if not run.uploads_paused:
        check_processing(PROCESSING_CHECK, run)
    recount_tops(run)
    if uploads := upload_result(run):
        recount_unprocessed(uploads, run)
    run_or_stop(CLEAN, run)


def ask_about_waiting(run: Run) -> None:
    """If earlier runs set videos aside until the user can fix what they need, ask whether they did. Yes puts the
    videos back in line, ahead of newer ones. No, or no answer in time, leaves them waiting for the next run."""
    waiting = with_db(run.open_matches, lambda matches: matches.waiting_for_user())
    if not waiting:
        return
    listed = "\n".join(f"Video {video.label}: {video.reason}" for video in waiting[:WAITING_LISTED])
    if len(waiting) > WAITING_LISTED:
        listed += f"\n...and {len(waiting) - WAITING_LISTED} more."
    waiting_count = counted(len(waiting), "video")
    timeout = run.settings.answer_timeout
    run.log.warning("Asking you whether to put the %s waiting for you back in line.", waiting_count)
    answer = run.ask(
        f"Earlier runs set {waiting_count} aside until you fix what is wrong:\n\n{listed}\n\n"
        "Fixed? Yes puts every video set aside back in line, ahead of newer videos. No leaves them waiting, and the "
        f"next run asks again. Without an answer within {describe_wait(timeout)}, it works as No.",
        Buttons.YES_NO,
        timeout,
    )
    if answer == Answer.YES:
        resumed = with_db(run.open_matches, lambda matches: matches.resume_waiting())
        run.log.info("Put %s back in line, as you chose.", counted(resumed, "video"))
    elif answer == Answer.NO:
        run.log.info("Left the %s waiting for you, as you chose.", waiting_count)
    else:
        run.log.warning("Left the %s waiting for you: nobody answered within %s.", waiting_count,
                        describe_wait(timeout))
        run.notices.append(f"{waiting_count} still waiting for you. The next run asks you again.")


def upload_result(run: Run) -> StageResult | None:
    """What the upload stage did so far in the run, once it started."""
    return next((result for result in run.results if result.stage is UPLOAD), None)


def videos_made(run: Run) -> int:
    """How many videos and tops the run put on YouTube, with their thumbnail, that YouTube didn't fail to process."""
    uploads = upload_result(run)
    return (uploads.done if uploads else 0) + len(run.tops.made)


def fill_batch(size: int, run: Run) -> list[int]:
    """The IDs of the batch's videos: up to `size` of those in progress, the closest to YouTube first. If there are
    fewer, ask the scraper for the rest: it finds other matches for the videos that lost one, and replays for new
    videos. Once it found fewer than asked for earlier in the run, only the videos that lost a match since are left
    to ask for."""
    in_progress, incomplete = with_db(
        run.open_matches, lambda matches: (matches.videos_in_progress(), matches.count_incomplete_videos()))
    wanted = size - len(in_progress)
    if wanted > 0 and (incomplete or not run.no_more_replays):
        result = run_or_stop(scrape_step(wanted), run)
        found = len(in_progress)
        in_progress = with_db(run.open_matches, lambda matches: matches.videos_in_progress())
        found = len(in_progress) - found
        if found < wanted:
            run.no_more_replays = f"no more replays to make videos of{result.reason()}"
            run.log.warning("The scraper found the replays of %d of %s, so the run asks it for no more%s", found,
                            counted(wanted, "video"), result.reason())
    return in_progress[:size]


def run_batch(batch: Sequence[int], run: Run) -> None:
    """Take the videos whose IDs are in `batch` through the stages. Each stage's result is added to the run's results
    as it starts. The rendered shorts get their packages before the uploads, even while those are paused. The ready ones
    go up after each video, then after the last stage, for those of the videos that failed."""
    for stage in STAGES:
        result = run.result(stage)
        if stage is not UPLOAD:
            run_stage(stage, batch, result, run)
            continue
        package_shorts(run)
        if run.uploads_paused:
            run.log.info("Skipping the uploads: they are paused for this run.")
            continue
        run_stage(stage, batch, result, run, after_each=lambda: upload_shorts_after_video(run))
        upload_shorts(run)


def why_no_more_batches(run: Run) -> str | None:
    """Why the run starts no more batches, if a batch paused uploads or set a video aside for the user."""
    if run.uploads_paused:
        return "uploads are paused."
    if any(result.waiting for result in run.results):
        return "a video waits for you."
    return None


def make_due_top(run: Run) -> bool:
    """With tops on, `make_top`, then upload the ready shorts and clean up, as after a batch. Returns whether the run
    looks again at what to do next: YouTube got the top, or takes no more uploads for now."""
    if not run.top.enabled:
        return False
    paused = run.uploads_paused
    if not make_top(run):
        return run.uploads_paused != paused
    upload_shorts_after_video(run)
    clean_up(run)
    return True


def run_batches(videos: int, batch_size: int, run: Run) -> None:
    """Package the shorts earlier runs left, clean up what else they left and ask about the videos waiting for the
    user. Then take batches of up to `batch_size` videos through the stages, cleaning up after each, until `videos`
    videos are on YouTube. A top that is due is made before the next batch, and counts as one video. The videos in
    progress count too and go first, and a later batch makes up for each one that failed or lost a match. The shorts go
    up after the videos, and never count toward them.

    The run makes fewer videos, and tells the user why at the end, if the scraper runs out of replays, or once a
    batch sets a video aside for the user or pauses uploads. Raises RunStopped if the run can't go on, and after the
    clean-up of a batch in which the renderer failed too many matches."""
    run.log.info("Putting %s on YouTube, in batches of up to %d.", counted(videos, "video"), batch_size)
    package_shorts(run)
    clean_up(run)
    ask_about_waiting(run)
    batch, short_because = 0, None
    while short_because is None and (made := videos_made(run)) < videos:
        if make_due_top(run):
            short_because = why_no_more_batches(run)
            continue
        batch += 1
        run.progress.batch(batch)
        run.log.info("Batch %d: %d of %s on YouTube so far.", batch, made, counted(videos, "video"))
        size = min(batch_size, videos - made)
        videos_in_batch = fill_batch(size, run)
        if not videos_in_batch:
            run.log.info("Nothing waits for any stage.")
            upload_shorts(run)
            short_because = run.no_more_replays
            break
        run_batch(videos_in_batch, run)
        clean_up(run)
        if run.halted:
            raise RunStopped(run.halted)
        short_because = why_no_more_batches(run)
    made = videos_made(run)
    run.log.info("Videos on YouTube: %d of %d.", made, videos)
    if made < videos:
        run.notices.append(f"The run put {made} of {counted(videos, 'video')} on YouTube: {short_because}")


def mode(check_only: bool, job: str | None = None) -> Mode:
    """What the log and the user call what the orchestrator does: a run, a check with --check, or one job's run with
    --job."""
    if check_only:
        return "check"
    return "job" if job else "run"


def use_settings(run: Run, raw_settings: Mapping[str, Any], videos_argument: str | None) -> int:
    """Check the settings as read from settings.toml, and the --videos argument if given. The run takes its own, and
    passes the jobs theirs through the environment it runs them with. Returns how many videos the run is to put on
    YouTube. Raises SettingsError with every problem found."""
    settings, videos = run_settings(raw_settings, videos_argument, run.dotenv_keys)
    run.settings = settings.run
    run.shorts_enabled = settings.shorts.enabled
    run.top = settings.top
    run.environ.update(job_environment(settings))
    return videos


def start_progress(run: Run, name: Mode, job: str | None, videos: int) -> None:
    """Start the status the UI shows: for a run, with how many videos it puts on YouTube and how many it put there so
    far, and for --job, with the job."""
    if name == "run":
        run.progress.start(name, videos=videos, made=lambda: videos_made(run))
    else:
        run.progress.start(name, job=job)


def with_run_lock(run: Run, raw_settings: Mapping[str, Any], videos_argument: str | None, name: Mode,
                  work: Callable[[int], None], busy: str | None = None, job: str | None = None) -> bool:
    """Check the settings as read from settings.toml and `videos_argument`, the --videos argument if given. Make sure
    Docker runs, start the DB and apply its migrations. Then take the run lock and do `work` with how many videos the
    run is to put on YouTube, keeping the status the UI shows, with `job` for --job, while it holds the lock. If another
    run holds the lock, stop because it is `busy`, or leave the jobs to it when there is no `busy` reason. Returns
    whether it got through it all. The lock is released when it returns."""
    try:
        videos = use_settings(run, raw_settings, videos_argument)
    except SettingsError as error:
        list_problems("Invalid setting", error.problems, run)
        one = len(error.problems) == 1
        return run_stopped(run, f"{counted(len(error.problems), 'setting')} {'is' if one else 'are'} invalid. "
                                f"Fix {'it' if one else 'each one'}, then try again.", name)
    try:
        check_docker(run)
        run_steps(START, run.log, run.execute)
        with run.open_matches() as matches:
            if not matches.try_lock(RUN_LOCK):
                if busy:
                    return run_stopped(run, f"another orchestrator run is in progress. {busy}", name)
                run.log.info("Another orchestrator run is in progress, so this one leaves the jobs to it.")
                return True
            start_progress(run, name, job, videos)
            try:
                work(videos)
            finally:
                run.progress.end()
    except RunStopped as error:
        return run_stopped(run, str(error), name)
    except psycopg.Error as error:
        return run_stopped(run, f"DB error: {error}", name)
    return True


def run_pipeline(run: Run, raw_settings: Mapping[str, Any], videos_argument: str | None,
                 check_only: bool = False) -> bool:
    """With the settings checked, Docker running and the DB started, unless another run is in progress, make sure every
    job is ready, then run the batches. With `check_only`, it stops once everything is checked, and fails if the LLM is
    not ready, which a run goes on without. Returns whether it got through it all."""

    def work(videos: int) -> None:
        check_ready(run, llm_required=check_only)
        if not check_only:
            run_batches(videos, run.settings.batch_size, run)

    busy = "Checking now would get in its way, such as by finding OBS recording." if check_only else None
    return with_run_lock(run, raw_settings, videos_argument, mode(check_only), work, busy)


def job_run_step(job: str, count: int | None, check_only: bool) -> Step:
    """The step --job runs: the job's check with `check_only`, else one run of it as the pipeline runs it, which for
    the scraper finds the replays of up to `count` videos."""
    if check_only:
        return JOB_CHECKS[job]
    return scrape_step(count) if job == SCRAPER else JOB_STEPS[job]


def run_one_job(run: Run, raw_settings: Mapping[str, Any], step: Step, check_only: bool = False) -> bool:
    """For developers: with the settings checked, Docker running and the DB started, unless another run is in progress,
    run `step` once, without trying it again or asking anything, after starting the LLM for the metadata job. Returns
    whether it exited with 0."""

    def work(_: int) -> None:
        if step.name in (METADATA, SHORTS_METADATA):
            start_llm(run, required=check_only)
        result = start_step(step, run.log, run.execute)
        if result.exit_code != 0:
            raise stopped(step, result)

    busy = "Running a job now would get in its way."
    return with_run_lock(run, raw_settings, None, mode(check_only, step.name), work, busy, step.name)


def run_top_job(run: Run, raw_settings: Mapping[str, Any], check_only: bool = False) -> bool:
    """For developers: with the settings checked, Docker running and the DB started, unless another run is in progress,
    make the top in progress, or the next one if it is due, as a run does, whatever top.enabled. With `check_only`,
    only make sure its four jobs are ready. Returns whether YouTube got it, or none was due."""

    def work(_: int) -> None:
        if check_only:
            run_checks(run, tuple(TOP_CHECKS.values()))
        elif not make_top(run):
            lost = next((note.reason for note in run.tops.failed), None)
            if reason := run.tops.set_aside or run.uploads_paused or lost:
                raise RunStopped(reason)
            log_goals_waiting(run)

    busy = "Running a job now would get in its way."
    return with_run_lock(run, raw_settings, None, mode(check_only, TOP), work, busy, TOP)


def run_stopped(run: Run, reason: str, name: str = "run") -> bool:
    """Log why the run, or the check with `name` "check", stopped, and put it first among what to tell the user.
    Returns False, as it failed."""
    run.log.error("%s stopped: %s", name.capitalize(), reason)
    run.notices.insert(0, f"The {name} stopped: {reason}")
    return False


def save_result(path: Path, result: RunResult) -> None:
    """Write how the run ended to `path`, for the UI that started it. A result that can't be written is printed, and
    doesn't change the exit code."""
    try:
        write_result(path, result)
    except OSError as error:
        print(f"Could not write the result to {path}: {error}", file=sys.stderr)


def run_result(run: Run, succeeded: bool) -> RunResult:
    """How the run ended: whether it got through it all, what it tells the user at the end, and each match or
    video that failed in it."""
    return RunResult(succeeded=succeeded, notices=run.notices, failed=failures(run))


def tell_notices(run: Run, log_path: Path) -> None:
    """Tell the user what needs them, if anything, in a box that doesn't hold the run open."""
    if not run.notices:
        return
    try:
        run.tell("\n\n".join([*run.notices, f"The log: {log_path}"]))
    except OSError as error:
        run.log.warning("Could not show what needs you in a pop-up: %s", error)


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """The command line's arguments. Exits with code 2 and says why if they don't go together."""
    parser = argparse.ArgumentParser(description="Run the pipeline until the videos asked for are on YouTube.")
    parser.add_argument(
        "--videos", metavar="N",
        help="how many videos to put on YouTube, counting those already in progress (default: run.video_count in "
             "settings.toml)",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="only make sure everything is ready to run: Docker, the DB, and each job's settings and services",
    )
    parser.add_argument(
        "--job", choices=JOBS,
        help="for developers: run only this job, once, with the settings of settings.toml, as the pipeline runs it, "
             "without trying it again; top makes a whole top, trying again as a run does; with --check, only its check",
    )
    parser.add_argument("--count", metavar="N", help="with --job scraper: how many videos to find replays for")
    parser.add_argument("--result", metavar="FILE", type=Path,
                        help="for the UI: once it ends, write how it ended to this file, as JSON")
    arguments = parser.parse_args(argv)
    if arguments.job and arguments.videos is not None:
        parser.error("--videos is for a run of the pipeline, not for --job.")
    scraping = arguments.job == SCRAPER and not arguments.check
    if arguments.count is not None and not scraping:
        parser.error("--count only goes with --job scraper, without --check.")
    if scraping:
        if arguments.count is None:
            parser.error("--job scraper needs --count N, how many videos to find replays for.")
        try:
            arguments.count = parse_count("--count", arguments.count)
        except ValueError as error:
            parser.error(str(error))
    return arguments


def stop_without_log(reason: str, name: str, pop_up: bool, result: Path | None = None) -> NoReturn:
    """Stop before the log is open, with `reason` on the console, in a pop-up with `pop_up`, and in the `result` file
    if given, and exit code 1."""
    message = f"The {name} stopped: {reason}"
    print(message, file=sys.stderr)
    if result:
        save_result(result, RunResult(succeeded=False, notices=[message]))
    if pop_up:
        try:
            popups.tell(message)
        except OSError as error:
            print(f"Could not show it in a pop-up: {error}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    arguments = parse_arguments()
    load_dotenv(ENV_FILE)
    # Player names are not all in the console's code page, such as when Task Scheduler redirects the output.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    name = mode(arguments.check, arguments.job)
    try:
        use_published_db()
    except SystemExit:
        # It printed why. The orchestrator's own exit codes are 0, 1 and 130, not the jobs' JobExit codes.
        sys.exit(1)
    try:
        raw_settings = read_settings_file()
        logs_dir = logs_folder(raw_settings)
    except SettingsError as error:
        # --job is run by hand from a console, which shows what happened.
        stop_without_log(str(error), name, pop_up=not arguments.job, result=arguments.result)
    today = date.today()
    started = time.monotonic()
    name = name.capitalize()

    try:
        with open_log(logs_dir, today) as log:
            progress = Progress(status_file(logs_dir), log)
            run = Run(log, execute=progress.track_steps(run_step), ask=progress.track_questions(popups.ask),
                      progress=progress, dotenv_keys=tuple(dotenv_values(ENV_FILE)))
            log.info("%s started.", name)
            try:
                if arguments.job == TOP:
                    succeeded = run_top_job(run, raw_settings, arguments.check)
                elif arguments.job:
                    step = job_run_step(arguments.job, arguments.count, arguments.check)
                    succeeded = run_one_job(run, raw_settings, step, arguments.check)
                else:
                    succeeded = run_pipeline(run, raw_settings, arguments.videos, arguments.check)
            except KeyboardInterrupt:
                log_summary(run)
                log.error("%s interrupted.", name)
                sys.exit(INTERRUPTED_EXIT_CODE)
            log_summary(run)
            summarize_shorts(run)
            summarize_tops(run)
            if succeeded:
                log.info("%s finished in %s.", name, timedelta(seconds=round(time.monotonic() - started)))
            if not arguments.job:
                tell_notices(run, log_file(logs_dir, today))
            if arguments.result:
                save_result(arguments.result, run_result(run, succeeded))
    except OSError as error:
        sys.exit(f"Could not write the log in {logs_dir}: {error}")

    if not succeeded:
        sys.exit(1)


if __name__ == "__main__":
    main()
