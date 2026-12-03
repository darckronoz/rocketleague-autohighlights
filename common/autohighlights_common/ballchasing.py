"""Authenticated access to the ballchasing.com API."""

import requests

API_BASE_URL = "https://ballchasing.com/api"
TIMEOUT_SECONDS = 30


def create_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers["Authorization"] = token
    return session
