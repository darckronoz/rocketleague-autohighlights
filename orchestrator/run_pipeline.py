"""Run the pipeline until the videos asked for are on YouTube: make sure Docker runs, start the DB and apply its
migrations, and make sure every job is ready, which is all --check does. Then clean the files of the uploaded and failed
matches, and ask about the matches waiting for the user. Then, batch after batch, finish the matches in progress, scrape
new replays to fill the batch, take it through each job, from download to upload, and clean again.

Runs with Windows Python on the PC that runs the jobs, so it can also start the renderer, which drives the game and OBS.
"""

import argparse
import logging
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NoReturn

import psycopg
from dotenv import load_dotenv

import popups
from autohighlights_common.jobs import parse_count, use_published_db
from autohighlights_common.matches import MatchRepository, MatchStatus

from popups import Answer, Buttons
from readiness import check_docker, check_ready
from settings import Settings, SettingsError, check_settings, job_environment, logs_folder, read_settings_file
from stages import (
    Run,
    Stage,
    StageResult,
    UPLOADS,
    check_processing,
    counted,
    describe_wait,
    list_problems,
    log_summary,
    matches_count,
    recount_unprocessed,
    run_or_stop,
    run_stage,
    waiting_in,
    with_db,
)
from steps import REPO_DIR, RunStopped, Step, compose_step, job_step, renderer_step, run_steps

ENV_FILE = REPO_DIR / ".env"
LOG_FORMAT = "%(asctime)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
INTERRUPTED_EXIT_CODE = 130
# Held while a run lasts: two runs at once would drive OBS and the game together, and take each other's matches.
RUN_LOCK = "orchestrator"
# The most matches waiting for the user that the question at the start of a run lists, so it fits on the screen.
WAITING_LISTED = 10

START = (
    compose_step("db", "Starting the DB", "db", "up", "--detach", "--wait", "db"),
    compose_step("migrate", "Applying the DB migrations", "db", "run", "--rm", "-T", "migrate"),
)
UPLOAD = Stage(job_step("uploader", "Uploading"), "Uploaded", UPLOADS)
STAGES = (
    Stage(job_step("downloader", "Downloading"), "Downloaded", waiting_in(MatchStatus.READY)),
    Stage(renderer_step("Rendering"), "Rendered", waiting_in(MatchStatus.DOWNLOADED), limit_failures=True),
    Stage(job_step("editor", "Editing"), "Edited", waiting_in(MatchStatus.RENDERED)),
    Stage(job_step("metadata", "Making the thumbnail and title for"), "Thumbnail and title made",
          waiting_in(MatchStatus.EDITED, without_title=True)),
    UPLOAD,
)
PROCESSING_CHECK = job_step("uploader", "Checking which uploaded videos YouTube finished processing")
CLEAN = job_step("cleaner", "Cleaning the files of the uploaded and failed matches")


def scrape_step(count: int) -> Step:
    """One run of the scraper that registers up to `count` new replays."""
    return job_step("scraper", f"Scraping {counted(count, 'new replay')}", SCRAPE_COUNT=str(count))


def run_settings(raw: Mapping[str, Any], videos_argument: str | None) -> tuple[Settings, int]:
    """The settings as read from settings.toml, checked, and how many videos the run is to put on YouTube: the
    --videos argument if given, else run.video_count. Raises SettingsError with every problem found in both."""
    problems: list[str] = []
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
    """Mark uploaded the videos YouTube finished processing, unless uploads are paused, and stop counting those it
    could not process. Then delete the files of every uploaded or failed match. Raises RunStopped if a step fails."""
    if not run.uploads_paused:
        check_processing(PROCESSING_CHECK, run)
    if uploads := upload_result(run):
        recount_unprocessed(uploads, run)
    run_or_stop(CLEAN, run)


def ask_about_waiting(run: Run) -> None:
    """If earlier runs set matches aside until the user can fix what they need, ask whether they did. Yes puts the
    matches back in line, ahead of newer ones. No, or no answer in time, leaves them waiting for the next run."""
    waiting = with_db(run.open_matches, lambda matches: matches.waiting_for_user())
    if not waiting:
        return
    listed = "\n".join(f"{match.ballchasing_id}: {match.reason}" for match in waiting[:WAITING_LISTED])
    if len(waiting) > WAITING_LISTED:
        listed += f"\n...and {len(waiting) - WAITING_LISTED} more."
    waiting_count = matches_count(len(waiting))
    timeout = run.settings.answer_timeout
    run.log.warning("Asking you whether to put the %s waiting for you back in line.", waiting_count)
    answer = run.ask(
        f"Earlier runs set {waiting_count} aside until you fix what is wrong:\n\n{listed}\n\n"
        "Fixed? Yes puts every match set aside back in line, ahead of newer matches. No leaves them waiting, and the "
        f"next run asks again. Without an answer within {describe_wait(timeout)}, it works as No.",
        Buttons.YES_NO,
        timeout,
    )
    if answer == Answer.YES:
        resumed = with_db(run.open_matches, lambda matches: matches.resume_waiting())
        run.log.info("Put %s back in line, as you chose.", matches_count(resumed))
    elif answer == Answer.NO:
        run.log.info("Left the %s waiting for you, as you chose.", waiting_count)
    else:
        run.log.warning("Left the %s waiting for you: nobody answered within %s.", waiting_count,
                        describe_wait(timeout))
        run.notices.append(f"{waiting_count} still waiting for you. The next run asks you again.")


def in_progress(matches: MatchRepository, stages: Sequence[Stage] = STAGES) -> int:
    """How many matches wait for one of `stages`. For all of them, the default, these are the matches in progress.
    A match waiting for the user, a failed one and one whose video YouTube has wait for no stage."""
    return sum(stage.queue.count(matches) for stage in stages)


def upload_result(run: Run) -> StageResult | None:
    """What the upload stage did so far in the run, once it started."""
    return next((result for result in run.results if result.stage is UPLOAD), None)


def videos_made(run: Run) -> int:
    """How many videos the run put on YouTube, with their thumbnail, that YouTube didn't fail to process."""
    uploads = upload_result(run)
    return uploads.done if uploads else 0


def fill_batch(size: int, run: Run) -> bool:
    """Scrape the new replays it takes to have `size` matches in progress, unless the scraper ran out of new replays
    earlier in the run. Returns whether any match waits for a stage."""
    waiting = with_db(run.open_matches, in_progress)
    wanted = size - waiting
    if wanted <= 0 or run.no_more_replays:
        return waiting > 0
    result = run_or_stop(scrape_step(wanted), run)
    added = with_db(run.open_matches, in_progress) - waiting
    if added < wanted:
        run.no_more_replays = f"no more new replays to scrape{result.reason()}"
        run.log.warning("The scraper added %d of %s, so the run asks it for no more%s", added,
                        counted(wanted, "new replay"), result.reason())
    return waiting + added > 0


def run_batch(size: int, run: Run) -> None:
    """Take a batch of `size` matches through the stages. Each stage takes only what the batch still needs from it:
    the matches already past it count, so the batch finishes the matches closest to YouTube. Each stage's result is
    added to the run's results as it starts."""
    for index, stage in enumerate(STAGES):
        result = run.result(stage)
        if stage is UPLOAD and run.uploads_paused:
            run.log.info("Skipping the uploads: they are paused for this run.")
            continue
        ahead = with_db(run.open_matches, lambda matches: in_progress(matches, STAGES[index + 1:]))
        run_stage(stage, size - ahead, result, run)


def why_no_more_batches(run: Run) -> str | None:
    """Why the run starts no more batches, if a batch paused uploads or set a match aside for the user."""
    if run.uploads_paused:
        return "uploads are paused."
    if any(result.waiting for result in run.results):
        return "a match waits for you."
    return None


def run_batches(videos: int, batch_size: int, run: Run) -> None:
    """Clean up what earlier runs left and ask about the matches waiting for the user. Then take batches of up to
    `batch_size` matches through the stages, cleaning up after each, until `videos` videos are on YouTube. The matches
    in progress count toward them and go first, and a later batch makes up for each match that failed.

    The run makes fewer videos, and tells the user why at the end, if the scraper runs out of new replays, or once a
    batch sets a match aside for the user or pauses uploads. Raises RunStopped if the run can't go on, and after the
    clean-up of a batch in which the renderer failed too many matches."""
    run.log.info("Putting %s on YouTube, in batches of up to %d.", counted(videos, "video"), batch_size)
    clean_up(run)
    ask_about_waiting(run)
    batch, short_because = 0, None
    while short_because is None and (made := videos_made(run)) < videos:
        batch += 1
        run.log.info("Batch %d: %d of %s on YouTube so far.", batch, made, counted(videos, "video"))
        size = min(batch_size, videos - made)
        if not fill_batch(size, run):
            run.log.info("Nothing waits for any stage.")
            short_because = run.no_more_replays
            break
        run_batch(size, run)
        clean_up(run)
        if run.halted:
            raise RunStopped(run.halted)
        short_because = why_no_more_batches(run)
    made = videos_made(run)
    run.log.info("Videos on YouTube: %d of %d.", made, videos)
    if made < videos:
        run.notices.append(f"The run put {made} of {counted(videos, 'video')} on YouTube: {short_because}")


def mode(check_only: bool) -> str:
    """What the log and the user call what the orchestrator does: a run, or a check with --check."""
    return "check" if check_only else "run"


def use_settings(run: Run, raw_settings: Mapping[str, Any], videos_argument: str | None) -> int:
    """Check the settings as read from settings.toml, and the --videos argument if given. The run takes its own, and
    passes the jobs theirs through the environment it runs them with. Returns how many videos the run is to put on
    YouTube. Raises SettingsError with every problem found."""
    settings, videos = run_settings(raw_settings, videos_argument)
    run.settings = settings.run
    run.environ.update(job_environment(settings))
    return videos


def run_pipeline(run: Run, raw_settings: Mapping[str, Any], videos_argument: str | None,
                 check_only: bool = False) -> bool:
    """Check the settings as read from settings.toml, make sure Docker runs, start the DB, and unless another run is in
    progress, make sure every job is ready, then run the batches. `videos_argument` is the --videos argument, if given.
    With `check_only`, it stops once everything is checked. Returns whether it got through it all. The run lock is
    released when it returns."""
    name = mode(check_only)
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
                if check_only:
                    return run_stopped(run, "another orchestrator run is in progress. Checking now would get in its "
                                            "way, such as by finding OBS recording.", name)
                run.log.info("Another orchestrator run is in progress, so this one leaves the jobs to it.")
                return True
            check_ready(run)
            if not check_only:
                run_batches(videos, run.settings.batch_size, run)
    except RunStopped as error:
        return run_stopped(run, str(error), name)
    except psycopg.Error as error:
        return run_stopped(run, f"DB error: {error}", name)
    return True


def run_stopped(run: Run, reason: str, name: str = "run") -> bool:
    """Log why the run, or the check with `name` "check", stopped, and put it first among what to tell the user.
    Returns False, as it failed."""
    run.log.error("%s stopped: %s", name.capitalize(), reason)
    run.notices.insert(0, f"The {name} stopped: {reason}")
    return False


def tell_notices(run: Run, log_path: Path) -> None:
    """Tell the user what needs them, if anything, in a box that doesn't hold the run open."""
    if not run.notices:
        return
    try:
        run.tell("\n\n".join([*run.notices, f"The log: {log_path}"]))
    except OSError as error:
        run.log.warning("Could not show what needs you in a pop-up: %s", error)


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the pipeline until the videos asked for are on YouTube.")
    parser.add_argument(
        "--videos", metavar="N",
        help="how many videos to put on YouTube, counting the matches already in progress (default: run.video_count in "
             "settings.toml)",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="only make sure everything is ready to run: Docker, the DB, and each job's settings and services",
    )
    return parser.parse_args()


def stop_without_log(reason: str, name: str) -> NoReturn:
    """Stop before the log is open, with `reason` on the console and in a pop-up, and exit code 1."""
    message = f"The {name} stopped: {reason}"
    print(message, file=sys.stderr)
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
    name = mode(arguments.check)
    try:
        use_published_db()
    except SystemExit:
        # It printed why. The orchestrator's own exit codes are 0, 1 and 130, not the jobs' JobExit codes.
        sys.exit(1)
    try:
        raw_settings = read_settings_file()
        logs_dir = logs_folder(raw_settings)
    except SettingsError as error:
        stop_without_log(str(error), name)
    today = date.today()
    started = time.monotonic()
    name = name.capitalize()

    try:
        with open_log(logs_dir, today) as log:
            run = Run(log)
            log.info("%s started.", name)
            try:
                succeeded = run_pipeline(run, raw_settings, arguments.videos, arguments.check)
            except KeyboardInterrupt:
                log_summary(run)
                log.error("%s interrupted.", name)
                sys.exit(INTERRUPTED_EXIT_CODE)
            log_summary(run)
            if succeeded:
                log.info("%s finished in %s.", name, timedelta(seconds=round(time.monotonic() - started)))
            tell_notices(run, log_file(logs_dir, today))
    except OSError as error:
        sys.exit(f"Could not write the log in {logs_dir}: {error}")

    if not succeeded:
        sys.exit(1)


if __name__ == "__main__":
    main()
