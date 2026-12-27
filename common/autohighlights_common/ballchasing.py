"""Authenticated access to the ballchasing.com API."""

from http import HTTPStatus
from pathlib import Path

import requests

API_BASE_URL = "https://ballchasing.com/api"
TIMEOUT_SECONDS = 30
DOWNLOAD_CHUNK_BYTES = 64 * 1024


def create_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers["Authorization"] = token
    return session


def ping(session: requests.Session) -> None:
    """Check that ballchasing can be reached and accepts the session's token. Raises requests.HTTPError, with 401 for
    a missing or wrong token, or another requests.RequestException if ballchasing can't be reached."""
    session.get(f"{API_BASE_URL}/", timeout=TIMEOUT_SECONDS).raise_for_status()


def download_file(session: requests.Session, url: str, dest: Path) -> None:
    """Stream `url` into `dest`. `dest` only appears once the whole file has been received."""
    partial = dest.with_name(f"{dest.name}.part")
    try:
        with session.get(url, stream=True, timeout=TIMEOUT_SECONDS) as response:
            if not response.ok:
                # Read while the stream is open, so the error message can show the body.
                _ = response.content
                response.raise_for_status()
            with partial.open("wb") as file:
                for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                    file.write(chunk)
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)


def gone(error: requests.HTTPError) -> bool:
    """Whether it says that the replay is no longer on ballchasing. Any other error may go away."""
    return error.response.status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE)
