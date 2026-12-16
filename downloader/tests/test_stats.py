import json

import pytest
import requests

from autohighlights_common.ballchasing import API_BASE_URL
from autohighlights_common.matches import MatchStats, PlayerStats

from stats import fetch_stats, parse_stats

REPLAY = {
    "id": "a",
    "overtime": True,
    "blue": {
        "players": [{
            "name": "Pro",
            "id": {"platform": "steam", "id": "1"},
            "stats": {
                "core": {"shots": 6, "goals": 2, "saves": 4, "assists": 1, "score": 734, "epic_saves": 1,
                         "flip_resets": 3, "mvp": True},
                "demo": {"inflicted": 1, "taken": 2},
            },
        }],
    },
    "orange": {"players": [{"name": "Rival", "id": {"platform": "epic", "id": "2"}}]},
}
STATS = MatchStats(overtime=True, players=(
    PlayerStats("steam", "1", "blue", score=734, goals=2, assists=1, saves=4, epic_saves=1, shots=6, flip_resets=3,
                demos_inflicted=1, demos_taken=2),
    PlayerStats("epic", "2", "orange"),
))


def session_answering(monkeypatch, status: int, body: dict) -> tuple[requests.Session, list[str]]:
    """A session whose requests all get `body`, and the URLs it was asked for."""
    asked = []

    def send(request: requests.PreparedRequest, **_) -> requests.Response:
        asked.append(request.url)
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response._content = json.dumps(body).encode()
        return response

    session = requests.Session()
    monkeypatch.setattr(session, "send", send)
    return session, asked


def test_parse_stats_reads_every_player_and_takes_a_missing_stat_as_0():
    assert parse_stats(REPLAY) == STATS


def test_parse_stats_takes_a_missing_overtime_as_none_and_a_missing_team_as_empty():
    assert parse_stats({"blue": {}}) == MatchStats(overtime=False, players=())


def test_fetch_stats_asks_for_the_replay(monkeypatch):
    session, asked = session_answering(monkeypatch, 200, REPLAY)

    assert fetch_stats(session, "a") == STATS
    assert asked == [f"{API_BASE_URL}/replays/a"]


def test_fetch_stats_raises_for_a_replay_that_is_gone(monkeypatch):
    session, _ = session_answering(monkeypatch, 404, {"error": "replay not found"})

    with pytest.raises(requests.HTTPError) as raised:
        fetch_stats(session, "a")

    assert raised.value.response.status_code == 404
