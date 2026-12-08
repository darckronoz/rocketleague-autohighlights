"""Run the pipeline: start the DB and apply its migrations, clean the files of the uploaded and failed matches, ask
about the matches waiting for the user, scrape new replays, take a batch of matches through each job, from download to
upload, then clean again.

Runs with Windows Python on the PC that runs the jobs, so it can also start the renderer, which drives the game and OBS.
"""

import logging
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from autohighlights_common.jobs import parse_count, resolve_host_dir, use_published_db
from autohighlights_common.matches import MatchRepository, MatchStatus

from popups import ANSWER_TIMEOUT, Answer, Buttons
from stages import (
    Run,
    Stage,
    StageResult,
    UPLOADS,
    check_processing,
    describe_wait,
    log_summary,
    matches_count,
    run_or_stop,
    run_stage,
    waiting_in,
    with_db,
)
from steps import REPO_DIR, RunStopped, compose_step, job_step, renderer_step, run_steps

ORCHESTRATOR_DIR = Path(__file__).resolve().parent
ENV_FILE = REPO_DIR / ".env"
DEFAULT_LOGS_DIR = "../data/logs"
DEFAULT_BATCH_SIZE = "5"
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
SCRAPE = job_step("scraper", "Scraping new replays")
UPLOAD = Stage(job_step("uploader", "Uploading"), "Uploaded", UPLOADS)
STAGES = (
    Stage(job_step("downloader", "Downloading"), "Downloaded", waiting_in(MatchStatus.READY)),
    Stage(renderer_step("Rendering"), "Rendered", waiting_in(MatchStatus.DOWNLOADED)),
    Stage(job_step("editor", "Editing"), "Edited", waiting_in(MatchStatus.RENDERED)),
    Stage(job_step("metadata", "Making the thumbnail and title for"), "Thumbnail and title made",
          waiting_in(MatchStatus.EDITED, without_title=True)),
    UPLOAD,
)
PROCESSING_CHECK = job_step("uploader", "Checking which uploaded videos YouTube finished processing")
CLEAN = job_step("cleaner", "Cleaning the files of the uploaded and failed matches")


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
    """Mark uploaded the videos YouTube finished processing, unless uploads are paused, then delete the files of every
    uploaded or failed match. Raises RunStopped if either step fails."""
    if not run.uploads_paused:
        check_processing(PROCESSING_CHECK, run)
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
    run.log.warning("Asking you whether to put the %s waiting for you back in line.", waiting_count)
    answer = run.ask(
        f"Earlier runs set {waiting_count} aside until you fix what is wrong:\n\n{listed}\n\n"
        "Fixed? Yes puts every match set aside back in line, ahead of newer matches. No leaves them waiting, and the "
        f"next run asks again. Without an answer within {describe_wait(ANSWER_TIMEOUT)}, it works as No.",
        Buttons.YES_NO,
    )
    if answer == Answer.YES:
        resumed = with_db(run.open_matches, lambda matches: matches.resume_waiting())
        run.log.info("Put %s back in line, as you chose.", matches_count(resumed))
    elif answer == Answer.NO:
        run.log.info("Left the %s waiting for you, as you chose.", waiting_count)
    else:
        run.log.warning("Left the %s waiting for you: nobody answered within %s.", waiting_count,
                        describe_wait(ANSWER_TIMEOUT))
        run.notices.append(f"{waiting_count} still waiting for you. The next run asks you again.")


def scrape(run: Run) -> bool:
    """Scrape new replays. If none is new, the user is told at the end of the run. Returns whether any match waits
    for a stage, new or left by earlier runs."""
    before = with_db(run.open_matches, lambda matches: matches.count())
    result = run_or_stop(SCRAPE, run)
    if with_db(run.open_matches, lambda matches: matches.count()) > before:
        return True
    run.notices.append(f"The scraper added no matches{result.reason()}")
    if with_db(run.open_matches,
               lambda matches: any(stage.queue.next_match(matches) is not None for stage in STAGES)):
        return True
    run.log.info("Nothing waits for any stage.")
    return False


def run_batch(batch_size: int, run: Run) -> None:
    """Clean up what earlier runs left, ask about the matches waiting for the user, scrape new replays, take up to
    `batch_size` matches through each stage, then clean up again. Each stage's result is added to the run's results
    as it starts. If the scraper added no matches and none waits for a stage, the run ends right after it. Raises
    RunStopped if the run can't go on."""
    clean_up(run)
    ask_about_waiting(run)
    if not scrape(run):
        return
    for stage in STAGES:
        result = StageResult(stage)
        run.results.append(result)
        if stage is UPLOAD and run.uploads_paused:
            run.log.info("Skipping the uploads: they are paused for this run.")
            continue
        run_stage(stage, batch_size, result, run)
    clean_up(run)


def run_pipeline(run: Run) -> bool:
    """Start the DB, then run a batch unless another run is in progress. Returns whether the run got through it all.
    The run lock is released when it returns."""
    try:
        batch_size = parse_count("BATCH_SIZE", os.getenv("BATCH_SIZE") or DEFAULT_BATCH_SIZE)
    except ValueError as error:
        return run_stopped(run, str(error))
    try:
        run_steps(START, run.log, run.execute)
        with MatchRepository.from_env() as matches:
            if not matches.try_lock(RUN_LOCK):
                run.log.info("Another orchestrator run is in progress, so this one leaves the jobs to it.")
                return True
            run_batch(batch_size, run)
    except RunStopped as error:
        return run_stopped(run, str(error))
    except psycopg.Error as error:
        return run_stopped(run, f"DB error: {error}")
    return True


def run_stopped(run: Run, reason: str) -> bool:
    """Log why the run stopped, and put it first among what to tell the user. Returns False, as the run failed."""
    run.log.error("Run stopped: %s", reason)
    run.notices.insert(0, f"The run stopped: {reason}")
    return False


def tell_notices(run: Run, log_path: Path) -> None:
    """Tell the user what needs them, if anything, in a box that doesn't hold the run open."""
    if not run.notices:
        return
    try:
        run.tell("\n\n".join([*run.notices, f"The log: {log_path}"]))
    except OSError as error:
        run.log.warning("Could not show what needs you in a pop-up: %s", error)


def main() -> None:
    load_dotenv(ENV_FILE)
    # Player names are not all in the console's code page, such as when Task Scheduler redirects the output.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        use_published_db()
    except SystemExit:
        # It printed why. The orchestrator's own exit codes are 0, 1 and 130, not the jobs' JobExit codes.
        sys.exit(1)
    logs_dir = resolve_host_dir("LOGS_HOST_DIR", DEFAULT_LOGS_DIR, ORCHESTRATOR_DIR)
    today = date.today()
    started = time.monotonic()

    try:
        with open_log(logs_dir, today) as log:
            run = Run(log)
            log.info("Run started.")
            try:
                succeeded = run_pipeline(run)
            except KeyboardInterrupt:
                log_summary(run)
                log.error("Run interrupted.")
                sys.exit(INTERRUPTED_EXIT_CODE)
            log_summary(run)
            if succeeded:
                log.info("Run finished in %s.", timedelta(seconds=round(time.monotonic() - started)))
            tell_notices(run, log_file(logs_dir, today))
    except OSError as error:
        sys.exit(f"Could not write the log in {logs_dir}: {error}")

    if not succeeded:
        sys.exit(1)


if __name__ == "__main__":
    main()
