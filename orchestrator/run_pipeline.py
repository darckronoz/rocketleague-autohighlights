"""Run the pipeline: start the DB and apply its migrations, clean the files of the uploaded matches, scrape new replays,
take a batch of matches through each job, from download to upload, then clean again.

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

from stages import (
    OpenMatches,
    Stage,
    StageResult,
    check_processing,
    log_summary,
    run_stage,
    waiting_in,
    waiting_upload,
)
from steps import REPO_DIR, RunStep, RunStopped, compose_step, job_step, renderer_step, run_step, run_steps

ORCHESTRATOR_DIR = Path(__file__).resolve().parent
ENV_FILE = REPO_DIR / ".env"
DEFAULT_LOGS_DIR = "../data/logs"
DEFAULT_BATCH_SIZE = "5"
LOG_FORMAT = "%(asctime)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
INTERRUPTED_EXIT_CODE = 130
# Held while a run lasts: two runs at once would drive OBS and the game together, and take each other's matches.
RUN_LOCK = "orchestrator"

START = (
    compose_step("db", "Starting the DB", "db", "up", "--detach", "--wait", "db"),
    compose_step("migrate", "Applying the DB migrations", "db", "run", "--rm", "-T", "migrate"),
)
SCRAPE = job_step("scraper", "Scraping new replays")
STAGES = (
    Stage(job_step("downloader", "Downloading"), "Downloaded", waiting_in(MatchStatus.READY)),
    Stage(renderer_step("Rendering"), "Rendered", waiting_in(MatchStatus.DOWNLOADED)),
    Stage(job_step("editor", "Editing"), "Edited", waiting_in(MatchStatus.RENDERED)),
    Stage(job_step("metadata", "Making the thumbnail and title for"), "Thumbnail and title made",
          waiting_in(MatchStatus.EDITED, without_title=True)),
    Stage(job_step("uploader", "Uploading"), "Uploaded", waiting_upload),
)
PROCESSING_CHECK = job_step("uploader", "Checking which uploaded videos YouTube finished processing")
CLEAN = job_step("cleaner", "Cleaning the files of the uploaded matches")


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


def clean_up(log: logging.Logger, open_matches: OpenMatches = MatchRepository.from_env,
             run: RunStep = run_step) -> None:
    """Mark uploaded the videos YouTube finished processing, then delete the files of every uploaded match. Raises
    RunStopped if either step fails."""
    check_processing(PROCESSING_CHECK, log, open_matches, run)
    run_steps((CLEAN,), log, run)


def run_batch(batch_size: int, log: logging.Logger, results: list[StageResult],
              open_matches: OpenMatches = MatchRepository.from_env, run: RunStep = run_step) -> None:
    """Clean up what earlier runs left, scrape new replays, take up to `batch_size` matches through each stage, then
    clean up again. Each stage's result is added to `results` as it starts. Raises RunStopped if the run can't go
    on."""
    clean_up(log, open_matches, run)
    run_steps((SCRAPE,), log, run)
    for stage in STAGES:
        result = StageResult(stage)
        results.append(result)
        run_stage(stage, batch_size, result, log, open_matches, run)
    clean_up(log, open_matches, run)


def run_pipeline(log: logging.Logger, results: list[StageResult]) -> bool:
    """Start the DB, then run a batch unless another run is in progress. Returns whether the run got through it all."""
    try:
        batch_size = parse_count("BATCH_SIZE", os.getenv("BATCH_SIZE") or DEFAULT_BATCH_SIZE)
    except ValueError as error:
        log.error("Run stopped: %s", error)
        return False
    try:
        run_steps(START, log)
        with MatchRepository.from_env() as matches:
            if not matches.try_lock(RUN_LOCK):
                log.info("Another orchestrator run is in progress, so this one leaves the jobs to it.")
                return True
            run_batch(batch_size, log, results)
    except RunStopped as error:
        log.error("Run stopped: %s", error)
        return False
    except psycopg.Error as error:
        log.error("Run stopped: DB error: %s", error)
        return False
    return True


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
    started = time.monotonic()
    results: list[StageResult] = []

    try:
        with open_log(logs_dir, date.today()) as log:
            log.info("Run started.")
            try:
                succeeded = run_pipeline(log, results)
            except KeyboardInterrupt:
                log_summary(results, log)
                log.error("Run interrupted.")
                sys.exit(INTERRUPTED_EXIT_CODE)
            log_summary(results, log)
            if succeeded:
                log.info("Run finished in %s.", timedelta(seconds=round(time.monotonic() - started)))
    except OSError as error:
        sys.exit(f"Could not write the log in {logs_dir}: {error}")

    if not succeeded:
        sys.exit(1)


if __name__ == "__main__":
    main()
