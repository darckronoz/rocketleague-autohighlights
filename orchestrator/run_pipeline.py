"""Run the pipeline's steps in order: start the DB, apply its migrations and scrape new replays.

Runs with Windows Python on the PC that runs the jobs, so it can also start the renderer, which drives the game and OBS.
"""

import logging
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

from autohighlights_common.jobs import resolve_host_dir

from steps import REPO_DIR, Step, compose_step, job_step, run_step

ORCHESTRATOR_DIR = Path(__file__).resolve().parent
ENV_FILE = REPO_DIR / ".env"
DEFAULT_LOGS_DIR = "../data/logs"
LOG_FORMAT = "%(asctime)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
INTERRUPTED_EXIT_CODE = 130

PIPELINE = (
    compose_step("db", "Starting the DB", "db", "up", "--detach", "--wait", "db"),
    compose_step("migrate", "Applying the DB migrations", "db", "run", "--rm", "-T", "migrate"),
    job_step("scraper", "Scraping new replays"),
)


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


def run_pipeline(steps: Iterable[Step], log: logging.Logger) -> bool:
    """Run the steps in order. Stops at the first one that fails, and returns whether they all succeeded."""
    for step in steps:
        try:
            exit_code = run_step(step, log)
        except OSError as error:
            log.error("Run stopped: could not run %s: %s", step.command[0], error)
            return False
        if exit_code != 0:
            log.error("Run stopped: %s exited with code %d.", step.name, exit_code)
            return False
    return True


def main() -> None:
    load_dotenv(ENV_FILE)
    # Player names are not all in the console's code page, such as when Task Scheduler redirects the output.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logs_dir = resolve_host_dir("LOGS_HOST_DIR", DEFAULT_LOGS_DIR, ORCHESTRATOR_DIR)
    started = time.monotonic()

    try:
        with open_log(logs_dir, date.today()) as log:
            log.info("Run started.")
            try:
                succeeded = run_pipeline(PIPELINE, log)
            except KeyboardInterrupt:
                log.error("Run interrupted.")
                sys.exit(INTERRUPTED_EXIT_CODE)
            if succeeded:
                log.info("Run finished in %s.", timedelta(seconds=round(time.monotonic() - started)))
    except OSError as error:
        sys.exit(f"Could not write the log in {logs_dir}: {error}")

    if not succeeded:
        sys.exit(1)


if __name__ == "__main__":
    main()
