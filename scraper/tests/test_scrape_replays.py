from collections.abc import Iterable, Iterator, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta
from uuid import UUID

import pytest
import requests

from autohighlights_common.ballchasing import API_BASE_URL
from autohighlights_common.jobs import TOKEN_HINT, JobExit
from autohighlights_common.matches import (
    PRIVATE_TEAM_SIZE,
    Account,
    Eligibility,
    Player,
    ProPlayer,
    Replay,
    SavedReplay,
)
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import ScraperJobSettings, ScraperSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import IncompleteVideo

from ballchasing import parse_replay
from builders import NOW, OTHER_MATCHUP, POTATO, PRIVATE, RANKED, TOM, ZEN, ids, saved
from grouping import Rotation
from scrape_replays import ListedReplays, check_ready, find_videos, scrape_count, summary

SETTINGS = ScraperSettings.model_validate(example_settings(ScraperJobSettings).scraper.model_dump() | {
    "players": ["tom | steam:1", "Potato | steam:2", "Zen | steam:3"],
    "playlists": [PRIVATE, RANKED],
    "since": "2026-11-01",
})
RANKED_ONLY = ScraperSettings.model_validate(SETTINGS.model_dump() | {"playlists": [RANKED]})
# A pro ballchasing tags, who is not on the list.
STRANGER = ProPlayer("stranger", "steam", "9")
ZEN_MATCHUP = ("steam:3", "steam:31", "steam:32", "steam:33", "steam:34", "steam:35")


def eligible(replay: SavedReplay, eligibility: Eligibility) -> bool:
    """What the repository's query takes, but the rule for two replays of one game."""
    return (replay.played_at >= eligibility.since and replay.duration_seconds >= eligibility.min_seconds
            and replay.playlist in eligibility.playlists
            and (replay.playlist != PRIVATE or len(replay.player_accounts or ()) == 2 * PRIVATE_TEAM_SIZE)
            and any(pro.account_id in eligibility.accounts for pro in replay.pro_players))


class FakeMatches:
    """The replays no video uses, by ID, and the videos made of them. `waiting` were saved by earlier runs."""

    def __init__(self, *waiting: SavedReplay, incomplete: Sequence[IncompleteVideo] = ()):
        self.unused = {replay.match_id: replay for replay in waiting}
        self.incomplete = list(incomplete)
        self.videos: list[tuple[str, list[int]]] = []
        self.repaired: dict[int, list[int]] = {}
        self.last: dict[Account, datetime] = {}

    def save_replay(self, replay: Replay) -> bool:
        match_id = UUID(replay.ballchasing_id).int
        if match_id in self.unused:
            return False
        self.unused[match_id] = SavedReplay(match_id, UUID(replay.ballchasing_id), replay.pro_players,
                                            replay.played_at, replay.duration_seconds, replay.playlist,
                                            replay.player_accounts)
        return True

    def unused_replays(self, eligibility: Eligibility) -> list[SavedReplay]:
        return sorted((replay for replay in self.unused.values() if eligible(replay, eligibility)),
                      key=lambda replay: replay.played_at, reverse=True)

    def count_unused_replays(self, eligibility: Eligibility) -> int:
        return len(self.unused_replays(eligibility))

    def last_videos(self) -> dict[Account, datetime]:
        return dict(self.last)

    def create_video(self, player: Player, match_ids: Sequence[int]) -> int:
        self._use(match_ids)
        self.videos.append((player.name, list(match_ids)))
        self.last[player.account] = NOW + timedelta(minutes=len(self.videos))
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


def listed(match_id: int, minutes: float, *pros: ProPlayer, days_ago: float, **fields) -> Replay:
    """The same replay as `saved` gives, as ballchasing lists it."""
    replay = saved(match_id, minutes, *pros, days_ago=days_ago, **fields)
    return Replay(str(replay.ballchasing_id), "https://example/replay", replay.pro_players, replay.playlist, 24,
                  replay.played_at, replay.duration_seconds, player_accounts=replay.player_accounts)


def then_fail(*replays: Replay) -> Iterator[Replay]:
    yield from replays
    raise AssertionError("Read past the replays it needed.")


def lists_of(*replays: Replay, settings: ScraperSettings = SETTINGS) -> dict[Account, list[Replay]]:
    """Each listed player's list on ballchasing, newest first."""
    newest_first = sorted(replays, key=lambda replay: replay.played_at, reverse=True)
    return {player.account: [replay for replay in newest_first
                             if any(pro.account == player.account for pro in replay.pro_players)]
            for player in settings.listed_players}


def unread(settings: ScraperSettings = SETTINGS) -> dict[Account, Iterator[Replay]]:
    """Lists that fail as soon as they are read."""
    return {player.account: then_fail() for player in settings.listed_players}


def find(matches: FakeMatches, lists: dict[Account, Iterable[Replay]], count: int,
         settings: ScraperSettings = SETTINGS) -> int:
    replays = ListedReplays(matches, lists, settings, NOW)
    return find_videos(matches, replays, Rotation(settings.listed_players, matches.last_videos()), settings, count)


def test_videos_come_from_the_recent_replays_without_reading_the_older_ones():
    matches = FakeMatches()
    lists = {TOM.account: then_fail(listed(1, 6, days_ago=1), listed(2, 6, days_ago=2), listed(3, 6, days_ago=8)),
             POTATO.account: then_fail(listed(4, 6, POTATO, days_ago=9)), ZEN.account: iter([])}

    found = find(matches, lists, 1)

    assert found == 1
    assert matches.videos == [("tom", [1, 2])]
    assert ids(matches.unused.values()) == [3, 4]


def test_only_listed_players_get_videos_even_when_others_have_the_newest_replays():
    matches = FakeMatches(saved(1, 6, STRANGER, days_ago=0.1), saved(2, 6, STRANGER, days_ago=0.2),
                          saved(3, 6, days_ago=1), saved(4, 6, days_ago=2))

    assert find(matches, lists_of(), 2) == 1
    assert matches.videos == [("tom", [3, 4])]


def test_a_listed_player_ballchasing_does_not_tag_as_pro_gets_videos():
    def untagged(replay_id: int, days_ago: float) -> Replay:
        zen = {"name": "Zen", "id": {"platform": "steam", "id": "3"}}
        other = {"name": "Other", "pro": True, "id": {"platform": "steam", "id": "8"}}
        return parse_replay({
            "id": str(UUID(int=replay_id)), "playlist_id": RANKED, "duration": 360,
            "date": (NOW - timedelta(days=days_ago)).isoformat(),
            "blue": {"goals": 1, "players": [zen]}, "orange": {"players": [other]},
        }, SETTINGS.eligibility.accounts, SETTINGS.playlists)

    matches = FakeMatches()

    assert find(matches, lists_of(untagged(1, 1), untagged(2, 2)), 1) == 1
    assert matches.videos == [("Zen", [1, 2])]


def test_nothing_played_before_since_is_used():
    matches = FakeMatches(saved(1, 6, days_ago=45), saved(2, 6, days_ago=46))

    assert find(matches, lists_of(), 1) == 0


def test_recent_replays_go_before_older_ones_and_private_before_ranked_within_each(capsys):
    matches = FakeMatches(
        saved(1, 6, playlist=PRIVATE, hours_ago=1), saved(2, 6, playlist=PRIVATE, hours_ago=2),
        saved(3, 6, POTATO, days_ago=1), saved(4, 6, POTATO, days_ago=2),
        saved(5, 6, ZEN, playlist=PRIVATE, accounts=ZEN_MATCHUP, days_ago=20),
        saved(6, 6, ZEN, playlist=PRIVATE, accounts=ZEN_MATCHUP, days_ago=20.1),
        saved(7, 6, days_ago=30), saved(8, 6, days_ago=31),
    )

    assert find(matches, lists_of(), 4) == 4

    assert matches.videos == [("tom", [1, 2]), ("Potato", [3, 4]), ("Zen", [5, 6]), ("tom", [7, 8])]
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("Video:")] == [
        "Video:    1 (tom, private): 2 matches, 12:00", "Video:    2 (Potato, ranked-doubles): 2 matches, 12:00",
        "Video:    3 (Zen, private): 2 matches, 12:00", "Video:    4 (tom, ranked-doubles): 2 matches, 12:00"]


def test_one_player_can_get_every_video_of_the_first_group():
    matches = FakeMatches(*(saved(each, 6, playlist=PRIVATE, hours_ago=each) for each in range(1, 5)),
                          saved(5, 6, POTATO, days_ago=1), saved(6, 6, POTATO, days_ago=2))

    assert find(matches, lists_of(), 2) == 2
    assert matches.videos == [("tom", [1, 2]), ("tom", [3, 4])]


def test_a_video_never_mixes_playlists():
    matches = FakeMatches(saved(1, 6, playlist=PRIVATE, hours_ago=1), saved(2, 6, days_ago=1))

    assert find(matches, lists_of(), 1) == 0


def test_three_runs_of_one_video_each_are_of_three_different_players():
    matches = FakeMatches(*(saved(each, 6, days_ago=each / 10) for each in range(1, 5)),
                          saved(5, 6, POTATO, days_ago=1), saved(6, 6, POTATO, days_ago=2),
                          saved(7, 6, ZEN, days_ago=3), saved(8, 6, ZEN, days_ago=4))

    for _ in range(3):
        assert find(matches, lists_of(), 1) == 1

    assert [name for name, _ in matches.videos] == ["tom", "Potato", "Zen"]


def test_the_player_whose_latest_video_is_the_oldest_goes_first():
    matches = FakeMatches(saved(1, 6, days_ago=1), saved(2, 6, days_ago=2), saved(3, 6, POTATO, days_ago=3),
                          saved(4, 6, POTATO, days_ago=4))
    matches.last = {TOM.account: NOW - timedelta(days=1), POTATO.account: NOW - timedelta(days=2),
                    ZEN.account: NOW - timedelta(days=3)}

    assert find(matches, lists_of(), 1) == 1
    assert matches.videos == [("Potato", [3, 4])]


def test_with_only_ranked_doubles_a_saved_private_replay_is_never_used():
    matches = FakeMatches(saved(1, 6, playlist=PRIVATE, hours_ago=1), saved(2, 6, playlist=PRIVATE, hours_ago=2))

    assert find(matches, lists_of(settings=RANKED_ONLY), 1, RANKED_ONLY) == 0


def test_a_player_with_recent_replays_goes_before_one_who_needs_older_ones():
    matches = FakeMatches()
    replays = [listed(1, 6, POTATO, days_ago=1), listed(2, 6, days_ago=2), listed(3, 6, days_ago=3),
               listed(4, 6, POTATO, days_ago=30)]

    assert find(matches, lists_of(*replays), 2) == 2
    assert matches.videos == [("tom", [2, 3]), ("Potato", [1, 4])]


def test_a_replay_saved_by_an_earlier_run_is_used_once_its_player_has_enough():
    matches = FakeMatches(saved(9, 5, days_ago=20))

    assert find(matches, lists_of(listed(1, 6, days_ago=1)), 1) == 1
    assert matches.videos == [("tom", [1, 9])]


def test_what_makes_no_video_is_saved_for_later():
    matches = FakeMatches()
    replays = ListedReplays(matches, lists_of(listed(1, 6, days_ago=1), listed(2, 9, POTATO, days_ago=40)), SETTINGS,
                            NOW)

    assert find_videos(matches, replays, Rotation(SETTINGS.listed_players, {}), SETTINGS, 3) == 0
    assert ids(matches.unused.values()) == [1, 2]
    assert replays.saved == 2


def test_matches_that_are_too_short_are_never_used():
    matches = FakeMatches(saved(1, 1, days_ago=1), saved(2, 9.5, days_ago=1))

    assert find(matches, lists_of(listed(3, 1.5, days_ago=2)), 1) == 0
    assert ids(matches.unused.values()) == [1, 2]


def test_no_replays_make_no_video():
    assert find(FakeMatches(), lists_of(), 2) == 0


def incomplete(*replays: SavedReplay, player: Player = TOM, video_id: int = 7) -> IncompleteVideo:
    return IncompleteVideo(video_id, player, replays)


def test_a_video_that_lost_a_match_gets_another_of_its_player_before_any_new_video_is_made(capsys):
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6))])
    replays = [listed(1, 5, POTATO, days_ago=1), listed(2, 6, POTATO, days_ago=1), listed(3, 6, days_ago=40)]

    assert find(matches, lists_of(*replays), 1) == 1

    assert matches.repaired == {7: [3]}
    assert matches.videos == []
    assert "Repaired: 7 (tom), with 1 new match: 2 matches, 12:00" in capsys.readouterr().out


def test_a_video_gets_another_match_of_its_own_playlist_only():
    matches = FakeMatches(saved(1, 6, playlist=PRIVATE, hours_ago=1), saved(2, 6, days_ago=2),
                          incomplete=[incomplete(saved(50, 6))])

    assert find(matches, lists_of(), 1) == 1
    assert matches.repaired == {7: [2]}


def test_a_repaired_private_video_keeps_its_6_accounts():
    kept = saved(50, 6, playlist=PRIVATE, hours_ago=30)
    matches = FakeMatches(saved(1, 5, playlist=PRIVATE, hours_ago=29, accounts=OTHER_MATCHUP),
                          saved(2, 5, playlist=PRIVATE, hours_ago=50), saved(3, 5, playlist=PRIVATE, hours_ago=31),
                          incomplete=[incomplete(kept)])

    assert find(matches, lists_of(), 1) == 1
    assert matches.repaired == {7: [3]}


def test_without_another_match_it_goes_on_if_it_still_lasts_long_enough():
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6), saved(51, 6))])

    assert find(matches, lists_of(listed(1, 9, days_ago=1)), 1) == 1
    assert matches.repaired == {7: []}


def test_a_video_of_a_player_no_longer_listed_gets_no_other_match_but_may_go_on():
    """Without reading any list."""
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6, STRANGER), saved(51, 6, STRANGER), player=STRANGER)])

    assert find(matches, unread(), 1) == 1
    assert matches.repaired == {7: []}


def test_a_video_of_a_player_no_longer_listed_is_let_go_once_it_is_too_short(capsys):
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6, STRANGER), player=STRANGER)])

    assert find(matches, lists_of(), 1) == 0

    assert "Dropped:  video 7 (stranger) lost a match" in capsys.readouterr().out
    assert ids(matches.unused.values()) == [50]


def test_a_video_of_a_playlist_no_longer_in_the_settings_gets_no_other_match(capsys):
    matches = FakeMatches(saved(1, 6, playlist=PRIVATE, hours_ago=2),
                          incomplete=[incomplete(saved(50, 6, playlist=PRIVATE, hours_ago=1))])

    assert find(matches, lists_of(settings=RANKED_ONLY), 1, RANKED_ONLY) == 0

    assert matches.repaired == {}
    assert "Dropped:  video 7 (tom) lost a match" in capsys.readouterr().out


def test_otherwise_its_matches_are_let_go_and_can_make_another_video(capsys):
    """Potato was in a match of tom's video too."""
    matches = FakeMatches(incomplete=[incomplete(saved(50, 6, TOM, POTATO))])

    assert find(matches, lists_of(listed(1, 6, POTATO, days_ago=1)), 1) == 1

    assert matches.repaired == {}
    assert matches.videos == [("Potato", [1, 50])]
    assert "Dropped:  video 7 (tom) lost a match" in capsys.readouterr().out


def test_the_next_incomplete_video_is_repaired_when_one_before_it_is_let_go():
    matches = FakeMatches(incomplete=[incomplete(saved(50, 2, POTATO), player=POTATO),
                                      incomplete(saved(60, 6), video_id=8), incomplete(saved(70, 6), video_id=9)])

    assert find(matches, lists_of(listed(1, 5, days_ago=1)), 1) == 1

    assert matches.repaired == {8: [1]}
    assert 50 in matches.unused


def test_each_video_is_printed_with_its_matches(capsys):
    find(FakeMatches(), lists_of(listed(1, 6, days_ago=1), listed(2, 6.5, days_ago=2)), 1)

    assert capsys.readouterr().out.splitlines()[:3] == [
        "Video:    1 (tom, ranked-doubles): 2 matches, 12:30",
        f"Match:    2026-12-15 12:00 UTC, 6:00, https://ballchasing.com/replay/{UUID(int=1)}",
        f"Match:    2026-12-14 12:00 UTC, 6:30, https://ballchasing.com/replay/{UUID(int=2)}",
    ]


@pytest.mark.parametrize("found, line", [
    (2, "Found:    the replays of 2 videos."),
    (1, "Found the replays of 1 of 2 videos: no other listed player has 2 to 4 unused private or ranked-doubles "
        "replays since 2026-11-01 that last 10 to 15 minutes together."),
    (0, "Found the replays of 0 of 2 videos: no listed player has 2 to 4 unused private or ranked-doubles replays "
        "since 2026-11-01 that last 10 to 15 minutes together."),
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
