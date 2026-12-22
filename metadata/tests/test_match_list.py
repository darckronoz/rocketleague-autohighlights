from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from autohighlights_common.matches import Match, MatchPlayer, Player
from autohighlights_common.settings import MetadataJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

from errors import MetadataFailed
from match_list import match_list, timestamp

METADATA = example_settings(MetadataJobSettings).metadata
LISTED = {("steam", "1"): "Dark", ("steam", "2"): "#Zen", ("steam", "3"): "Atow"}
PLAYERS = (
    MatchPlayer("Rival<3", "orange"),
    MatchPlayer("Mohammed", "blue", pov=True),
    MatchPlayer("ZenRL", "orange", platform="steam", platform_id="2"),
    MatchPlayer("AtowRL", "blue", platform="steam", platform_id="3"),
)
PLAYED = datetime(2026, 11, 3, 22, tzinfo=UTC)


def match(match_id: int, players: tuple[MatchPlayer, ...] = PLAYERS, played_at: datetime | None = PLAYED) -> Match:
    return Match(match_id, 7, uuid4(), "https://example/replay", None, players, played_at=played_at)


def listed(*matches: Match, starts=None) -> str:
    video = Video(7, Player("Dark", "steam", "1"), matches)
    return match_list(video, starts or [0] * len(matches), LISTED, METADATA)


@pytest.mark.parametrize(("seconds", "shown"), [
    (0, "0:00"), (312.4, "5:13"), (600.0000001, "10:00"), (59.5, "1:00"), (3725.2, "1:02:06"),
])
def test_a_start_is_rounded_up_so_that_a_click_lands_in_its_match(seconds, shown):
    assert timestamp(seconds) == shown


def test_each_match_has_a_line_in_the_order_they_play_with_when_it_starts():
    lines = listed(match(1), match(2), match(3), starts=[0, 312.4, 624.8]).splitlines()

    assert lines == [
        "Partidas:",
        "0:00 Partida 1: Dark, Atow vs. Rival3, Zen (noviembre de 2026)",
        "5:13 Partida 2: Dark, Atow vs. Rival3, Zen (noviembre de 2026)",
        "10:25 Partida 3: Dark, Atow vs. Rival3, Zen (noviembre de 2026)",
    ]


def test_the_players_have_their_listed_names_else_the_game_s_and_never_add_a_hashtag():
    unlisted = tuple(replace(player, platform=None, platform_id=None) for player in PLAYERS)

    assert listed(match(1, unlisted)).splitlines()[1] == "0:00 Partida 1: Dark, AtowRL vs. Rival3, ZenRL (noviembre de 2026)"


def test_the_month_is_the_one_in_utc():
    late = datetime(2026, 11, 30, 23, 30, tzinfo=timezone(-timedelta(hours=5)))

    assert listed(match(1, played_at=late)).endswith("(diciembre de 2026)")


def test_a_match_without_a_pov_or_a_date_fails_the_video():
    with pytest.raises(MetadataFailed, match="Match 2 has no POV player"):
        listed(match(1), match(2, PLAYERS[:1]))
    with pytest.raises(MetadataFailed, match="Match 1 has no date"):
        listed(match(1, played_at=None))
