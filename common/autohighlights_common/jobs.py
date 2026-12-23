"""Runtime helpers shared by the job entry points."""

import argparse
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from enum import IntEnum
from http import HTTPStatus
from pathlib import Path
from typing import NoReturn

import psycopg
import requests

# Added to a ballchasing error that says the API token is missing or wrong.
TOKEN_HINT = "Check BALLCHASING_API_TOKEN in the .env file at the repo root."
# Added to a missing secret, which the .env file at the repo root holds.
ENV_FILE_HINT = "Add it to the .env file at the repo root."
# Added to a missing or invalid value that the orchestrator gives the job, from settings.toml or its own.
ORCHESTRATOR_HINT = ("The orchestrator sets it from settings.toml at the repo root: run the job through the orchestrator "
                     "(see orchestrator/README.md).")


# The IDs of the shorts a job leaves alone with --shorts-only, separated by commas. Optional.
SKIP_SHORTS_ENV = "SKIP_SHORTS"


class JobExit(IntEnum):
    """Why a job exited without changing its match, so the orchestrator can act on it. Any other non-zero exit code,
    such as 1 for an uncaught exception, is an unexpected error. Docker's own codes (125 to 127) and signals (128 and
    up) are avoided."""

    # It may work if tried again later: a network error, a timeout, HTTP 429 or 5xx, a browser or ffmpeg that crashed.
    TEMPORARY = 75
    # YouTube's daily API quota is used up, or the channel reached its upload or thumbnail limit.
    YOUTUBE_LIMIT = 76
    # A setting, a file, a token, the sign-in, the DB or a full disk: the next match would fail the same way.
    SETUP = 78
    # The renderer needs someone at the PC: the game lost focus, or Rocket League, BakkesMod or OBS is not ready.
    NEEDS_USER = 79


def exit_job(code: JobExit, message: str) -> NoReturn:
    """Print `message` to stderr, as `sys.exit(message)` does, and exit with `code`."""
    print(message, file=sys.stderr)
    raise SystemExit(code)


def is_temporary_http_status(status: int) -> bool:
    """Whether an HTTP error status may go away if the request is sent again later."""
    return status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR


def require_env(name: str, hint: str = ENV_FILE_HINT) -> str:
    """The environment variable `name`. Exits with JobExit.SETUP if it is not set, with `hint` on where it comes
    from: the .env file by default, for a secret or the DB connection."""
    value = os.getenv(name, "").strip()
    if not value:
        exit_job(JobExit.SETUP, f"{name} is not set. {hint}")
    return value


def shorts_to_skip() -> frozenset[int]:
    """The IDs in SKIP_SHORTS. Exits with JobExit.SETUP if it isn't a list of them."""
    value = os.getenv(SKIP_SHORTS_ENV, "").strip()
    try:
        return frozenset(int(short_id) for short_id in value.split(",")) if value else frozenset()
    except ValueError:
        exit_job(JobExit.SETUP, f"{SKIP_SHORTS_ENV} must be the IDs of shorts separated by commas, not {value!r}. "
                                f"{ORCHESTRATOR_HINT}")


def check_writable(folder: Path, setting: str) -> None:
    """Exit with JobExit.SETUP unless `folder` is a folder the job can write to. `setting` is the key of settings.toml
    that sets it, such as folders.shorts."""
    if not folder.is_dir() or not os.access(folder, os.W_OK):
        exit_job(JobExit.SETUP, f"{folder} is not a folder this job can write to. Check {setting} in settings.toml.")


def parse_job_arguments(description: str, args: Sequence[str] | None = None,
                        shorts_only: bool = False) -> argparse.Namespace:
    """The job's command line, `args` or else the program's. `--check` asks the job to check the settings and
    services it needs, then exit without taking a match. With `shorts_only`, the job also takes `--shorts-only`, which
    asks it to do only its part of the shorts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--check", action="store_true",
        help="check the settings and services this job needs, then exit without taking a match",
    )
    if shorts_only:
        parser.add_argument("--shorts-only", action="store_true", help="do only this job's part of the shorts")
    return parser.parse_args(args)


def parse_count(name: str, value: str) -> int:
    """The setting `name` as a whole number of 1 or more. Raises ValueError with the reason otherwise."""
    try:
        count = int(value)
    except ValueError:
        count = 0
    if count < 1:
        raise ValueError(f"{name} must be a whole number of 1 or more, not {value!r}.")
    return count


def use_published_db() -> None:
    """Reach the DB on the port it is published on at 127.0.0.1, as a program that runs on the host and not in Docker
    must, unless POSTGRES_HOST and POSTGRES_PORT are set."""
    os.environ.setdefault("POSTGRES_HOST", "127.0.0.1")
    if not os.getenv("POSTGRES_PORT"):
        os.environ["POSTGRES_PORT"] = require_env("POSTGRES_HOST_PORT")


def _api_error(response: requests.Response) -> str:
    """What went wrong, as the `error` of ballchasing's JSON answer says, or the whole answer if it has none."""
    try:
        return str(response.json()["error"])
    except (ValueError, KeyError, TypeError):
        return response.text


@contextmanager
def exit_on_error() -> Iterator[None]:
    """Turn the expected job failures into a one-line message and the JobExit that says what kind they are."""
    try:
        yield
    except requests.HTTPError as error:
        status = error.response.status_code
        code = JobExit.TEMPORARY if is_temporary_http_status(status) else JobExit.SETUP
        message = f"ballchasing API error: {status} {_api_error(error.response)}"
        if status == HTTPStatus.UNAUTHORIZED:
            message = f"{message.rstrip('.')}. {TOKEN_HINT}"
        exit_job(code, message)
    except requests.RequestException as error:
        exit_job(JobExit.TEMPORARY, f"Request to ballchasing failed: {error}")
    except psycopg.Error as error:
        exit_job(JobExit.SETUP, f"Database error: {error}")
    except OSError as error:  # after RequestException, which is an OSError
        exit_job(JobExit.SETUP, f"File error: {error}")


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """The count and the noun, plural unless the count is 1: "1 video", "2 videos"."""
    return f"{count} {noun if count == 1 else plural or noun + 's'}"
