import json
from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest
import requests

from autohighlights_common.ballchasing import API_BASE_URL
from autohighlights_common.jobs import TOKEN_HINT, JobExit
from autohighlights_common.matches import MatchRepository, ProPlayer

from ballchasing import iter_recent_pro_replays
from scrape_replays import check_ready, register_new_replays, scrape_count


class FakeMatches:
    def __init__(self, tracked: Sequence[str] = ()):
        self.ids = list(tracked)

    def insert_if_new(self, ballchasing_id: str, download_url: str, pro_players: Sequence[ProPlayer]) -> bool:
        if ballchasing_id in self.ids:
            return False
        self.ids.append(ballchasing_id)
        return True


def replay(replay_id: str, platform_id: str | None = "76561198000000000") -> dict:
    pro = {"name": "Pro", "pro": True, "id": {"platform": "steam", "id": platform_id} if platform_id else {}}
    return {
        "id": replay_id,
        "replay_title": f"Replay {replay_id}",
        "date": "2026-12-05T12:00:00-05:00",
        "blue": {"goals": 3, "players": [pro, {"name": "Teammate", "id": {"platform": "epic", "id": "e1"}}]},
        "orange": {"goals": 1, "players": [{"name": "Rival", "id": {"platform": "epic", "id": "e2"}}]},
    }


def replays_then_fail(replays: Sequence[dict]) -> Iterator[dict]:
    yield from replays
    raise AssertionError("Read past the replays it needed.")


def test_register_new_replays_stops_at_the_count_without_reading_further():
    matches = FakeMatches()

    registered = register_new_replays(replays_then_fail([replay("a"), replay("b")]), matches, 2)

    assert registered == 2
    assert matches.ids == ["a", "b"]


def test_register_new_replays_skips_the_tracked_ones():
    matches = FakeMatches(tracked=["a", "c"])

    registered = register_new_replays([replay(replay_id) for replay_id in "abcd"], matches, 2)

    assert registered == 2
    assert matches.ids == ["a", "c", "b", "d"]


def test_register_new_replays_skips_a_pro_without_a_platform_id():
    matches = FakeMatches()

    registered = register_new_replays([replay("a", platform_id=None), replay("b")], matches, 2)

    assert registered == 1
    assert matches.ids == ["b"]


def test_register_new_replays_registers_fewer_when_the_list_runs_out():
    matches = FakeMatches(tracked=["b"])

    registered = register_new_replays([replay("a"), replay("b")], matches, 5)

    assert registered == 1
    assert matches.ids == ["b", "a"]


def test_register_new_replays_prints_each_registered_replay(capsys):
    register_new_replays([replay("a")], FakeMatches(), 1)

    output = capsys.readouterr().out
    assert "Title:    Replay a" in output
    assert "Pros:     Pro (steam, blue)" in output
    assert "Download: https://ballchasing.com/api/replays/a/file" in output


def test_scrape_count_reads_a_whole_number(monkeypatch):
    monkeypatch.setenv("SCRAPE_COUNT", " 5 ")

    assert scrape_count() == 5


@pytest.mark.parametrize("value", ["0", "-1", "abc", "2.5"])
def test_scrape_count_rejects_anything_but_a_whole_number_of_one_or_more(monkeypatch, capsys, value):
    monkeypatch.setenv("SCRAPE_COUNT", value)

    with pytest.raises(SystemExit) as exited:
        scrape_count()

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.startswith("SCRAPE_COUNT must be a whole number of 1 or more")


class FakeSession:
    """Answers every GET with `status`, and records the URLs."""

    def __init__(self, status: int):
        self.status = status
        self.urls: list[str] = []

    def get(self, url: str, timeout: float) -> requests.Response:
        self.urls.append(url)
        response = requests.Response()
        response.status_code = self.status
        response.url = url
        return response


@pytest.fixture
def db(monkeypatch) -> list[str]:
    """Stands in for the DB: records each connection the job opens."""
    opened = []
    monkeypatch.setattr(MatchRepository, "from_env", lambda: opened.append("connection") or nullcontext())
    return opened


def test_check_ready_connects_to_the_db_and_pings_ballchasing(db, capsys):
    session = FakeSession(200)

    check_ready(session)

    assert db == ["connection"]
    assert session.urls == [f"{API_BASE_URL}/"]
    assert capsys.readouterr().out.startswith("Ready:")


def test_check_ready_exits_with_setup_when_ballchasing_refuses_the_token(db, capsys):
    with pytest.raises(SystemExit) as exited:
        check_ready(FakeSession(401))

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip().endswith(TOKEN_HINT)


class OnePageSession:
    """A ballchasing session with one page of replays, which keeps what it was asked for."""

    def __init__(self, replays: Sequence[dict]):
        self.replays = list(replays)
        self.params: dict | None = None

    def get(self, url: str, params: dict | None = None, timeout: float | None = None) -> requests.Response:
        self.params = params
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"list": self.replays}).encode()
        return response


def test_iter_recent_pro_replays_asks_for_the_playlist_and_the_days_of_the_settings():
    session = OnePageSession([replay("a")])
    started = datetime.now(timezone.utc)

    assert [found["id"] for found in iter_recent_pro_replays(session, "ranked-standard", 3)] == ["a"]

    assert session.params["playlist"] == "ranked-standard"
    after = datetime.fromisoformat(session.params["replay-date-after"])
    assert started - timedelta(days=3, seconds=1) <= after <= datetime.now(timezone.utc) - timedelta(days=3)
