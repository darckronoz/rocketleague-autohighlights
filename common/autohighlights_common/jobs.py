"""Runtime helpers shared by the job entry points."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import requests


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        sys.exit(f"{name} is not set. Add it to the .env file at the repo root.")
    return value


def parse_count(name: str, value: str) -> int:
    """The setting `name` as a whole number of 1 or more. Raises ValueError with the reason otherwise."""
    try:
        count = int(value)
    except ValueError:
        count = 0
    if count < 1:
        raise ValueError(f"Invalid {name}: {value!r}. Use a whole number of 1 or more.")
    return count


def use_published_db() -> None:
    """Reach the DB on the port it is published on at 127.0.0.1, as a program that runs on the host and not in Docker
    must, unless POSTGRES_HOST and POSTGRES_PORT are set."""
    os.environ.setdefault("POSTGRES_HOST", "127.0.0.1")
    if not os.getenv("POSTGRES_PORT"):
        os.environ["POSTGRES_PORT"] = require_env("POSTGRES_HOST_PORT")


def resolve_host_dir(env_name: str, default: str, base: Path) -> Path:
    """A host folder from the environment, or `default`. A relative path is relative to `base`, the job's folder, as
    Docker Compose resolves the `*_HOST_DIR` paths for the jobs it runs."""
    return (base / (os.getenv(env_name) or default)).resolve()


@contextmanager
def exit_on_error() -> Iterator[None]:
    """Turn the expected job failures into a one-line message and a non-zero exit code."""
    try:
        yield
    except requests.HTTPError as error:
        sys.exit(f"ballchasing API error: {error.response.status_code} {error.response.text}")
    except requests.RequestException as error:
        sys.exit(f"Request to ballchasing failed: {error}")
    except psycopg.Error as error:
        sys.exit(f"Database error: {error}")
    except OSError as error:  # after RequestException, which is an OSError
        sys.exit(f"File error: {error}")
