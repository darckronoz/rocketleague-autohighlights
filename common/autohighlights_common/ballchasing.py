"""Authenticated access to the ballchasing.com API."""

import requests

API_BASE_URL = "https://ballchasing.com/api"
TIMEOUT_SECONDS = 30


def create_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers["Authorization"] = token
    return session


def ping(session: requests.Session) -> None:
    """Check that ballchasing can be reached and accepts the session's token. Raises requests.HTTPError, with 401 for
    a missing or wrong token, or another requests.RequestException if ballchasing can't be reached."""
    session.get(f"{API_BASE_URL}/", timeout=TIMEOUT_SECONDS).raise_for_status()
