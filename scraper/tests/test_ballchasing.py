import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

import pytest
import requests

from autohighlights_common.matches import Player, ProPlayer, Replay

from ballchasing import Throttle, iter_player_replays, parse_replay

ZEN = Player("Zen", "steam", "76561198144145654")
# Zen, and a player of the list ballchasing doesn't tag as pro.
LISTED = (ZEN.account_id, "epic:listed")
PLAYLISTS = ("private", "ranked-doubles")
SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def player(name: str, platform: str | None, platform_id: str | None, **fields) -> dict:
    return {"name": name, "id": {"platform": platform, "id": platform_id} if platform else {}} | fields


def listed(replay_id: str, playlist: str = "ranked-doubles", **fields) -> dict:
    """A replay as ballchasing lists it."""
    return {
        "id": replay_id,
        "rocket_league_id": f"game-{replay_id}",
        "playlist_id": playlist,
        "duration": 345,
        "season": 24,
        "date": "2026-12-05T12:00:00-05:00",
        "blue": {"goals": 3, "players": [
            player("Pro", "steam", "1", pro=True, mvp=True),
            player("Teammate", "epic", "e1"),
        ]},
        "orange": {"goals": 1, "players": [player("Rival", "epic", "e2", pro=True), player("Other", "steam", "2")]},
    } | fields


def private(replay_id: str, blue: int = 3, orange: int = 3, **fields) -> dict:
    """A private replay of Zen's, of `blue` against `orange` players, all with a platform ID."""
    return listed(replay_id, "private", blue={"goals": 2, "players": [
        player("Zen", ZEN.platform, ZEN.platform_id), *(player(f"Blue {each}", "steam", f"b{each}")
                                                       for each in range(1, blue))]},
        orange={"goals": 1, "players": [player(f"Orange {each}", "steam", f"o{each}") for each in range(orange)]},
        **fields)


def parse(replay: dict) -> Replay | None:
    return parse_replay(replay, LISTED, PLAYLISTS)


class FakeSession:
    """A ballchasing session that answers with the next of `pages`, and keeps what it was asked for."""

    def __init__(self, *pages: Sequence[dict]):
        self.pages = list(pages)
        self.asked: list[tuple[str, list | None]] = []

    def get(self, url: str, params: list | None = None, timeout: float | None = None) -> requests.Response:
        self.asked.append((url, params))
        page = {"list": self.pages.pop(0)}
        if self.pages:
            page["next"] = f"https://example/page{len(self.asked) + 1}"
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(page).encode()
        return response


class FakeClock:
    """A clock that only moves when the throttle sleeps, or when told to."""

    def __init__(self):
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def replays_of(session: FakeSession, playlists: Sequence[str] = PLAYLISTS) -> list[str]:
    clock = FakeClock()
    found = iter_player_replays(session, Throttle(clock=clock, sleep=clock.sleep), ZEN, playlists, SINCE, LISTED)
    return [replay.ballchasing_id for replay in found]


def test_a_listed_replay_has_what_the_scraper_needs():
    assert parse(listed("a")) == Replay(
        ballchasing_id="a",
        download_url="https://ballchasing.com/api/replays/a/file",
        pro_players=(ProPlayer("Pro", "steam", "1", "blue", mvp=True, on_winning_team=True),
                     ProPlayer("Rival", "epic", "e2", "orange")),
        playlist="ranked-doubles",
        season=24,
        played_at=datetime(2026, 12, 5, 12, tzinfo=timezone(timedelta(hours=-5))),
        duration_seconds=345,
        rocket_league_id="game-a",
        player_accounts=("epic:e1", "epic:e2", "steam:1", "steam:2"),
    )


def test_a_listed_player_ballchasing_does_not_tag_as_pro_counts_as_one():
    replay = listed("a", orange={"players": [player("Listed", "epic", "listed")]})

    assert [pro.name for pro in parse(replay).pro_players] == ["Pro", "Listed"]


def test_the_playlist_is_the_replay_s_own():
    assert parse(private("a")).playlist == "private"


@pytest.mark.parametrize("playlist", [None, "ranked-standard"])
def test_a_replay_of_a_playlist_the_settings_leave_out_is_left_out(playlist):
    assert parse(listed("a", playlist)) is None


def test_a_replay_without_a_season_is_kept():
    replay = listed("a")
    del replay["season"]

    assert parse(replay).season is None


def test_a_player_without_a_platform_id_leaves_the_accounts_unknown():
    replay = listed("a", blue={"players": [player("Pro", "steam", "1", pro=True), player("Guest", None, None)]})

    assert parse(replay).player_accounts is None


def test_a_private_replay_is_kept_only_with_3_known_players_on_each_team():
    assert parse(private("a")).player_accounts == (ZEN.account_id, "steam:b1", "steam:b2", "steam:o0", "steam:o1",
                                                   "steam:o2")
    assert parse(private("a", blue=2, orange=2)) is None
    assert parse(private("a", blue=4, orange=3)) is None
    assert parse(private("a", blue=4, orange=2)) is None
    unknown = private("a")
    unknown["orange"]["players"][0]["id"] = {}
    assert parse(unknown) is None


def test_a_pro_without_a_platform_id_does_not_count():
    unknown = {"name": "Pro", "pro": True, "id": {}}
    with_one = listed("a", blue={"players": [unknown]})
    with_none = listed("a", blue={"players": [unknown]}, orange={"players": [player("Other", "steam", "2")]})

    assert [pro.name for pro in parse(with_one).pro_players] == ["Rival"]
    assert parse(with_none) is None


def test_a_date_without_a_time_zone_is_read_as_utc():
    assert parse(listed("a", date="2026-12-05T12:00:00")).played_at == datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def test_a_replay_without_a_length_is_left_out():
    replay = listed("a")
    del replay["duration"]

    assert parse(replay) is None


def test_the_player_s_replays_of_the_playlists_since_the_date_are_asked_for_newest_first():
    session = FakeSession([listed("a")])

    assert replays_of(session) == ["a"]

    [(url, params)] = session.asked
    assert url == "https://ballchasing.com/api/replays"
    assert params == [("player-id", "steam:76561198144145654"), ("playlist", "private"),
                      ("playlist", "ranked-doubles"), ("replay-date-after", "2026-01-01T00:00:00Z"),
                      ("sort-by", "replay-date"), ("sort-dir", "desc"), ("count", 200)]


def test_only_the_playlists_of_the_settings_are_asked_for():
    session = FakeSession([listed("a"), private("b")])

    assert replays_of(session, ["ranked-doubles"]) == ["a"]
    assert [value for name, value in session.asked[0][1] if name == "playlist"] == ["ranked-doubles"]


def test_every_page_is_read_until_there_are_no_more():
    session = FakeSession([listed("a"), listed("b", season=23)], [listed("c", season=22)], [listed("d", season=8)])

    assert replays_of(session) == ["a", "b", "c", "d"]
    assert [params for _, params in session.asked[1:]] == [None, None]
    assert [url for url, _ in session.asked[1:]] == ["https://example/page2", "https://example/page3"]


def test_a_page_is_only_asked_for_once_the_one_before_is_used_up():
    session = FakeSession([listed("a")], [listed("b")])
    clock = FakeClock()

    next(iter_player_replays(session, Throttle(clock=clock, sleep=clock.sleep), ZEN, PLAYLISTS, SINCE, LISTED))

    assert len(session.asked) == 1


@pytest.mark.parametrize("page", [[], [{"id": "a"}]])
def test_a_list_without_any_usable_replay_gives_nothing(page):
    assert replays_of(FakeSession(page)) == []


def test_the_throttle_keeps_half_a_second_between_two_requests():
    clock = FakeClock()
    throttle = Throttle(clock=clock, sleep=clock.sleep)

    throttle.wait()
    clock.now += 0.2
    throttle.wait()
    clock.now += 0.7
    throttle.wait()

    assert clock.slept == [pytest.approx(0.3)]


def test_the_throttle_is_shared_by_the_lists_of_every_player():
    clock = FakeClock()
    throttle = Throttle(clock=clock, sleep=clock.sleep)
    for _ in range(2):
        list(iter_player_replays(FakeSession([listed("a")]), throttle, ZEN, PLAYLISTS, SINCE, LISTED))

    assert clock.slept == [0.5]
