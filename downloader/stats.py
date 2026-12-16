"""The players' stats in a replay, from ballchasing."""

import requests

from autohighlights_common.ballchasing import API_BASE_URL, TIMEOUT_SECONDS
from autohighlights_common.matches import MatchStats, PlayerStats

TEAMS = ("blue", "orange")


def fetch_stats(session: requests.Session, replay_id: str) -> MatchStats:
    """The stats of the replay's players. Raises requests.HTTPError, with 404 for a replay that is gone from
    ballchasing, or another requests.RequestException if ballchasing can't be reached."""
    response = session.get(f"{API_BASE_URL}/replays/{replay_id}", timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return parse_stats(response.json())


def parse_stats(replay: dict) -> MatchStats:
    """The stats in ballchasing's answer for one replay. A stat it leaves out is 0."""
    return MatchStats(
        overtime=replay.get("overtime", False),
        players=tuple(_player_stats(player, team)
                      for team in TEAMS for player in replay.get(team, {}).get("players", [])),
    )


def _player_stats(player: dict, team: str) -> PlayerStats:
    stats = player.get("stats", {})
    core, demo = stats.get("core", {}), stats.get("demo", {})
    return PlayerStats(
        platform=player.get("id", {}).get("platform"),
        platform_id=player.get("id", {}).get("id"),
        team=team,
        score=core.get("score", 0),
        goals=core.get("goals", 0),
        assists=core.get("assists", 0),
        saves=core.get("saves", 0),
        epic_saves=core.get("epic_saves", 0),
        shots=core.get("shots", 0),
        flip_resets=core.get("flip_resets", 0),
        demos_inflicted=demo.get("inflicted", 0),
        demos_taken=demo.get("taken", 0),
    )
