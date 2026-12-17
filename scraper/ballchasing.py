"""ballchasing.com API helpers to find the pro replays of the current season."""

from collections.abc import Iterator
from datetime import datetime, timezone

import requests

from autohighlights_common.ballchasing import API_BASE_URL, TIMEOUT_SECONDS
from autohighlights_common.matches import ProPlayer, Replay

PAGE_SIZE = 200
TEAMS = ("blue", "orange")


def iter_season_replays(session: requests.Session, playlist: str) -> Iterator[Replay]:
    """Yield the `playlist` replays of the current season that have a pro player, newest first. The current season is
    the newest one among the newest replays. Asks ballchasing for a page only once the one before is used up."""
    url: str | None = f"{API_BASE_URL}/replays"
    params: dict | None = {
        "playlist": playlist,
        "pro": "true",
        "sort-by": "replay-date",
        "sort-dir": "desc",
        "count": PAGE_SIZE,
    }
    season = None
    while url:
        response = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        page = response.json()
        replays = [replay for replay in page.get("list") or [] if "season" in replay]
        if season is None:
            season = max((replay["season"] for replay in replays), default=None)
        of_season = [replay for replay in replays if replay["season"] == season]
        if not of_season:
            return
        for replay in of_season:
            if parsed := parse_replay(replay, playlist):
                yield parsed
        url = page.get("next")
        params = None  # the `next` URL already carries the filters


def parse_replay(replay: dict, playlist: str) -> Replay | None:
    """The replay as ballchasing lists it, or None if no video can use it: without a length, or without a pro player
    the renderer could find, which it does by platform ID."""
    pros = tuple(pro for pro in pro_players(replay) if pro.platform and pro.platform_id)
    if not pros or "duration" not in replay:
        return None
    return Replay(
        ballchasing_id=replay["id"],
        download_url=f"{API_BASE_URL}/replays/{replay['id']}/file",
        pro_players=pros,
        playlist=playlist,
        season=replay["season"],
        played_at=parse_date(replay["date"]),
        duration_seconds=replay["duration"],
        rocket_league_id=replay.get("rocket_league_id"),
    )


def parse_date(date: str) -> datetime:
    """The game's date. Some replays don't say their time zone: theirs is read as UTC."""
    parsed = datetime.fromisoformat(date)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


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
