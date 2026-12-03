"""ballchasing.com API helpers to find recent ranked doubles replays with pro players."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import requests

API_BASE_URL = "https://ballchasing.com/api"
PLAYLIST = "ranked-doubles"
DAYS_BACK = 7
PAGE_SIZE = 200
TIMEOUT_SECONDS = 30
TEAMS = ("blue", "orange")


def create_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers["Authorization"] = token
    return session


def iter_recent_pro_replays(session: requests.Session) -> Iterator[dict]:
    """Yield the last DAYS_BACK days of PLAYLIST replays with a pro player, newest first."""
    replay_date_after = datetime.now(timezone.utc) - timedelta(days=DAYS_BACK)
    url: str | None = f"{API_BASE_URL}/replays"
    params: dict | None = {
        "playlist": PLAYLIST,
        "pro": "true",
        "replay-date-after": replay_date_after.isoformat(timespec="seconds"),
        "sort-by": "replay-date",
        "sort-dir": "desc",
        "count": PAGE_SIZE,
    }
    while url:
        response = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        page = response.json()
        yield from page.get("list", [])
        url = page.get("next")
        params = None  # the `next` URL already carries the filters


def pro_player_names(replay: dict) -> list[str]:
    return [
        player["name"]
        for team in TEAMS
        for player in replay.get(team, {}).get("players", [])
        if player.get("pro")
    ]


def download_url(replay_id: str) -> str:
    return f"{API_BASE_URL}/replays/{replay_id}/file"
