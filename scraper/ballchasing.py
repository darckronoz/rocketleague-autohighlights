"""ballchasing.com API helpers to find recent ranked doubles replays with pro players."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import requests

from autohighlights_common.ballchasing import API_BASE_URL, TIMEOUT_SECONDS
from autohighlights_common.matches import ProPlayer

PLAYLIST = "ranked-doubles"
DAYS_BACK = 7
PAGE_SIZE = 200
TEAMS = ("blue", "orange")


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


def pro_players(replay: dict) -> list[ProPlayer]:
    """The replay's pro players in ballchasing's order, blue team first.

    ballchasing leaves out `goals`, `mvp` and `pro` when they are zero or false.
    """
    goals = {team: replay.get(team, {}).get("goals", 0) for team in TEAMS}
    winner = None if goals["blue"] == goals["orange"] else max(goals, key=goals.get)
    return [
        ProPlayer(
            name=player["name"],
            platform=player.get("id", {}).get("platform"),
            platform_id=player.get("id", {}).get("id"),
            team=team,
            mvp=player.get("mvp", False),
            on_winning_team=team == winner,
        )
        for team in TEAMS
        for player in replay.get(team, {}).get("players", [])
        if player.get("pro")
    ]


def download_url(replay_id: str) -> str:
    return f"{API_BASE_URL}/replays/{replay_id}/file"
