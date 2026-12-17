from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from uuid import UUID

import pytest
import requests

from autohighlights_common.ballchasing import API_BASE_URL
from autohighlights_common.jobs import TOKEN_HINT, JobExit
from autohighlights_common.matches import Player, ProPlayer, Replay, SavedReplay
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import ScraperJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import IncompleteVideo

from builders import NOW, POTATO, TOM, ids, saved
from grouping import VideoRules
from scrape_replays import SeasonReplays, check_ready, find_videos, scrape_count, summary

SETTINGS = example_settings(ScraperJobSettings).scraper
RULES = VideoRules.from_settings(SETTINGS)


class FakeMatches:
    """The replays no video uses, by ID, and the videos made of them. `waiting` were saved by earlier runs."""

    def __init__(self, *waiting: SavedReplay, incomplete: Sequence[IncompleteVideo] = ()):
        self.unused = {replay.match_id: replay for replay in waiting}
        self.incomplete = list(incomplete)
        self.videos: list[tuple[str, list[int]]] = []
        self.repaired: dict[int, list[int]] = {}

    def save_replay(self, replay: Replay) -> bool:
        match_id = UUID(replay.ballchasing_id).int
        if match_id in self.unused:
            return False
        self.unused[match_id] = SavedReplay(match_id, UUID(replay.ballchasing_id), replay.pro_players,
                                            replay.played_at, replay.duration_seconds)
        return True

    def unused_replays(self, season: int, playlist: str) -> list[SavedReplay]:
        assert (season, playlist) == (24, SETTINGS.playlist)
        return sorted(self.unused.values(), key=lambda replay: replay.played_at, reverse=True)

    def create_video(self, player: Player, match_ids: Sequence[int]) -> int:
        self._use(match_ids)
        self.videos.append((player.name, list(match_ids)))
        return len(self.videos)

    def incomplete_videos(self) -> list[IncompleteVideo]:
        return self.incomplete

    def repair_video(self, video_id: int, match_ids: Sequence[int]) -> None:
        self._use(match_ids)
        self.repaired[video_id] = list(match_ids)

    def release_video(self, video_id: int) -> None:
        [video] = [video for video in self.incomplete if video.id == video_id]
        self.unused |= {replay.match_id: replay for replay in video.replays}

    def _use(self, match_ids: Sequence[int]) -> None:
        for match_id in match_ids:
            del self.unused[match_id]


def listed(match_id: int, minutes: float, *pros: ProPlayer, days_ago: float) -> Replay:
    """The same replay as `saved` gives, as ballchasing lists it."""
    replay = saved(match_id, minutes, *pros, days_ago=days_ago)
    return Replay(str(replay.ballchasing_id), "https://example/replay", replay.pro_players, SETTINGS.playlist, 24,
                  replay.played_at, replay.duration_seconds)


def then_fail(*replays: Replay) -> Iterator[Replay]:
    yield from replays
    raise AssertionError("Read past the replays it needed.")


def find(matches: FakeMatches, replays, count: int) -> int:
    return find_videos(matches, SeasonReplays(matches, replays, SETTINGS, NOW), RULES, count)


def test_videos_come_from_the_recent_replays_without_reading_the_rest_of_the_season():
    matches = FakeMatches()

    found = find(matches, then_fail(listed(1, 6, days_ago=1), listed(2, 6, days_ago=2), listed(3, 6, days_ago=8)), 1)

    assert found == 1
    assert matches.videos == [("tom", [1, 2])]
    assert ids(matches.unused.values()) == [3]


def test_a_player_with_recent_replays_goes_before_one_who_needs_older_ones():
    matches = FakeMatches()
    season = [listed(1, 6, POTATO, days_ago=1), listed(2, 6, days_ago=2), listed(3, 6, days_ago=3),
              listed(4, 6, POTATO, days_ago=30)]

    assert find(matches, season, 2) == 2
    assert matches.videos == [("tom", [2, 3]), ("Potato", [1, 4])]


def test_a_replay_saved_by_an_earlier_run_is_used_once_its_player_has_enough():
    matches = FakeMatches(saved(9, 5, days_ago=20))

    assert find(matches, [listed(1, 6, days_ago=1)], 1) == 1
    assert matches.videos == [("tom", [1, 9])]


def test_what_makes_no_video_is_saved_for_later():
    matches = FakeMatches()
    season = SeasonReplays(matches, [listed(1, 6, days_ago=1), listed(2, 9, POTATO, days_ago=40)], SETTINGS, NOW)

    assert find_videos(matches, season, RULES, 3) == 0
    assert ids(matches.unused.values()) == [1, 2]
    assert season.saved == 2


def test_matches_that_are_too_short_are_never_used():
    matches = FakeMatches(saved(1, 1, days_ago=1), saved(2, 9.5, days_ago=1))

    assert find(matches, [listed(3, 1.5, days_ago=2)], 1) == 0
    assert ids(matches.unused.values()) == [1, 2]


def test_a_season_without_replays_makes_no_video():
    assert find(FakeMatches(), [], 2) == 0


def incomplete(*replays: SavedReplay, player: Player = TOM, video_id: int = 7) -> IncompleteVideo:
    return IncompleteVideo(video_id, player, replays)


def test_a_video_that_lost_a_match_gets_another_of_its_player_before_any_new_video_is_made(capsys):
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6))])
    season = [listed(1, 5, POTATO, days_ago=1), listed(2, 6, POTATO, days_ago=1), listed(3, 6, days_ago=60)]

    assert find(matches, season, 1) == 1

    assert matches.repaired == {7: [3]}
    assert matches.videos == []
    assert "Repaired: 7 (tom), with 1 new match: 2 matches, 12:00" in capsys.readouterr().out


def test_without_another_match_it_goes_on_if_it_still_lasts_long_enough():
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6), saved(51, 6))])

    assert find(matches, [listed(1, 9, days_ago=1)], 1) == 1
    assert matches.repaired == {7: []}


def test_otherwise_its_matches_are_let_go_and_can_make_another_video(capsys):
    """Potato was in a match of tom's video too."""
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6, TOM, POTATO))])

    assert find(matches, [listed(1, 6, POTATO, days_ago=1)], 1) == 1

    assert matches.repaired == {}
    assert matches.videos == [("Potato", [1, 50])]
    assert "Dropped:  video 7 (tom) lost a match" in capsys.readouterr().out


def test_the_next_incomplete_video_is_repaired_when_one_before_it_is_let_go():
    matches = FakeMatches(incomplete=[incomplete(saved(50, 2, POTATO), player=POTATO), incomplete(saved(60, 6), video_id=8),
                                      incomplete(saved(70, 6), video_id=9)])

    assert find(matches, [listed(1, 5, days_ago=1)], 1) == 1

    assert matches.repaired == {8: [1]}
    assert 50 in matches.unused


def test_each_video_is_printed_with_its_matches(capsys):
    find(FakeMatches(), [listed(1, 6, days_ago=1), listed(2, 6.5, days_ago=2)], 1)

    assert capsys.readouterr().out.splitlines()[:3] == [
        "Video:    1 (tom): 2 matches, 12:30",
        f"Match:    2026-12-15 12:00 UTC, 6:00, https://ballchasing.com/replay/{UUID(int=1)}",
        f"Match:    2026-12-14 12:00 UTC, 6:30, https://ballchasing.com/replay/{UUID(int=2)}",
    ]


@pytest.mark.parametrize("found, line", [
    (2, "Found:    the replays of 2 videos."),
    (1, "Found the replays of 1 of 2 videos: no other player has 2 to 4 unused ranked-doubles replays of this season "
        "that last 10 to 15 minutes together."),
    (0, "Found the replays of 0 of 2 videos: no player has 2 to 4 unused ranked-doubles replays of this season that "
        "last 10 to 15 minutes together."),
])
def test_the_last_line_says_why_there_are_fewer_videos(found, line):
    assert summary(found, 2, SETTINGS) == line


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
