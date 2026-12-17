import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

import pytest
import requests

from autohighlights_common.matches import ProPlayer, Replay

from ballchasing import iter_season_replays, parse_replay


def listed(replay_id: str, season: int = 24, **fields) -> dict:
    """A replay as ballchasing lists it."""
    return {
        "id": replay_id,
        "rocket_league_id": f"game-{replay_id}",
        "duration": 345,
        "season": season,
        "date": "2026-12-05T12:00:00-05:00",
        "blue": {"goals": 3, "players": [
            {"name": "Pro", "pro": True, "mvp": True, "id": {"platform": "steam", "id": "1"}},
            {"name": "Teammate", "id": {"platform": "epic", "id": "e1"}},
        ]},
        "orange": {"goals": 1, "players": [{"name": "Rival", "pro": True, "id": {"platform": "epic", "id": "e2"}}]},
    } | fields


class FakeSession:
    """A ballchasing session that answers with the next of `pages`, and keeps what it was asked for."""

    def __init__(self, *pages: Sequence[dict]):
        self.pages = list(pages)
        self.asked: list[tuple[str, dict | None]] = []

    def get(self, url: str, params: dict | None = None, timeout: float | None = None) -> requests.Response:
        self.asked.append((url, params))
        page = {"list": self.pages.pop(0)}
        if self.pages:
            page["next"] = f"https://example/page{len(self.asked) + 1}"
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(page).encode()
        return response


def found(session: FakeSession) -> list[str]:
    return [replay.ballchasing_id for replay in iter_season_replays(session, "ranked-standard")]


def test_a_listed_replay_has_what_the_scraper_needs():
    assert parse_replay(listed("a"), "ranked-doubles") == Replay(
        ballchasing_id="a",
        download_url="https://ballchasing.com/api/replays/a/file",
        pro_players=(ProPlayer("Pro", "steam", "1", "blue", mvp=True, on_winning_team=True),
                     ProPlayer("Rival", "epic", "e2", "orange")),
        playlist="ranked-doubles",
        season=24,
        played_at=datetime(2026, 12, 5, 12, tzinfo=timezone(timedelta(hours=-5))),
        duration_seconds=345,
        rocket_league_id="game-a",
    )


def test_a_date_without_a_time_zone_is_read_as_utc():
    assert parse_replay(listed("a", date="2026-12-05T12:00:00"), "ranked-doubles").played_at == datetime(
        2026, 12, 5, 12, tzinfo=timezone.utc)


def test_a_pro_without_a_platform_id_does_not_count():
    unknown = {"name": "Pro", "pro": True, "id": {}}
    with_one = listed("a", blue={"players": [unknown]})
    with_none = listed("a", blue={"players": [unknown]}, orange={"players": []})

    assert [pro.name for pro in parse_replay(with_one, "ranked-doubles").pro_players] == ["Rival"]
    assert parse_replay(with_none, "ranked-doubles") is None


def test_a_replay_without_a_length_is_left_out():
    replay = listed("a")
    del replay["duration"]

    assert parse_replay(replay, "ranked-doubles") is None


def test_the_pro_replays_of_the_playlist_are_asked_for_newest_first():
    session = FakeSession([listed("a")])

    assert found(session) == ["a"]

    [(_, params)] = session.asked
    assert (params["playlist"], params["pro"], params["sort-by"], params["sort-dir"]) == (
        "ranked-standard", "true", "replay-date", "desc")


def test_the_list_is_read_page_by_page_until_the_season_ends():
    session = FakeSession([listed("a"), listed("b")], [listed("c"), listed("d", season=23)], [listed("e", season=23)],
                          [listed("f", season=23)])

    assert found(session) == ["a", "b", "c"]
    assert len(session.asked) == 3


def test_a_replay_of_an_older_season_with_a_wrong_date_does_not_hide_the_current_one():
    assert found(FakeSession([listed("old", season=22), listed("a"), listed("b")])) == ["a", "b"]


def test_a_page_is_only_asked_for_once_the_one_before_is_used_up():
    session = FakeSession([listed("a")], [listed("b")])

    next(iter_season_replays(session, "ranked-doubles"))

    assert len(session.asked) == 1


@pytest.mark.parametrize("page", [[], [{"id": "a"}]])
def test_a_list_without_any_replay_of_a_season_gives_nothing(page):
    assert found(FakeSession(page)) == []
