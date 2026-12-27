from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from autohighlights_common.highlights import (
    FrameTimeStatus,
    GoalScore,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    ShotSurface,
)
from autohighlights_common.matches import MatchPlayer, Player
from autohighlights_common.tops import Top, TopGoal, best_goals_first, popularity_of, scorer_view

REPLAY_ID = UUID(int=1)
NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
ZEN = Player("Zen", "steam", "11")
DARK = Player("Dark", "epic", "ABcd")
SONY = Player("Sony", "ps4", "sony-id")
LISTED = (ZEN, DARK, SONY)


def event(event_id: int = 1, order: int = 1, points: int = 1, height: float = 100.0,
          scorer: ReplayPlayer | None = None, by_recorded_player: bool = False) -> ReplayEvent:
    scorer = scorer or ReplayPlayer("key", "someone", "blue", "steam", "99", "")
    return ReplayEvent(order, 300, scorer.name, scorer.team, ScorerMatch.RESOLVED, scorer, by_recorded_player,
                       FrameTimeStatus.OK, -40.0, score=GoalScore(ShotSurface.AIR, height, 0, points), id=event_id)


def top_goal(popularity: int | None = 1, hours_ago: float = 0, **changes) -> TopGoal:
    return TopGoal(event(**changes), 1, REPLAY_ID, "https://example/replay", NOW - timedelta(hours=hours_ago),
                   popularity)


@pytest.mark.parametrize("better, worse", [
    # A listed player's worst goal is above anyone else's best one.
    (top_goal(popularity=9, points=1, height=10, hours_ago=9),
     top_goal(popularity=None, points=5, height=900, event_id=2)),
    (top_goal(popularity=9, points=3, height=10, hours_ago=9),
     top_goal(popularity=1, points=2, height=900, event_id=2)),
    (top_goal(popularity=1, height=10, hours_ago=9), top_goal(popularity=2, height=900, event_id=2)),
    (top_goal(height=500.5, hours_ago=9), top_goal(height=500, event_id=2)),
    (top_goal(hours_ago=1, order=1), top_goal(hours_ago=2, order=8, event_id=2)),
    (top_goal(order=3), top_goal(order=2, event_id=2)),
    (top_goal(event_id=3), top_goal(event_id=2)),
    # Between players who aren't listed.
    (top_goal(popularity=None, points=2, height=10), top_goal(popularity=None, points=1, height=900, event_id=2)),
    (top_goal(popularity=None, height=20), top_goal(popularity=None, height=10, event_id=2)),
], ids=["listed", "points", "popularity", "height", "most recent match", "most recent goal", "last saved",
        "unlisted points", "unlisted height"])
def test_each_rule_only_breaks_the_ties_of_those_before(better, worse):
    assert best_goals_first([worse, better]) == best_goals_first([better, worse]) == [better, worse]


@pytest.mark.parametrize("scorer, position", [
    (ReplayPlayer("k", "smurf", "blue", "steam", "11", ""), 1),
    (ReplayPlayer("k", "Dark", "blue", "epic", "", "abCD"), 2),
    # A listed name on another account, and a listed ID on another platform.
    (ReplayPlayer("k", "Zen", "blue", "steam", "12", ""), None),
    (ReplayPlayer("k", "Zen", "blue", "epic", "11", ""), None),
])
def test_a_scorer_s_popularity_is_their_account_s_position_in_the_list(scorer, position):
    assert popularity_of(event(scorer=scorer), SONY, LISTED) == position


def test_the_recorded_player_is_told_by_their_video_when_the_game_gives_no_id():
    goal = event(scorer=ReplayPlayer("k", "Sony", "blue", "ps4", "", ""), by_recorded_player=True)

    assert popularity_of(goal, SONY, LISTED) == 3
    assert popularity_of(replace(goal, by_recorded_player=False), SONY, LISTED) is None


@pytest.mark.parametrize("change", [{"score": None}, {"id": None}])
def test_a_top_only_takes_saved_goals_with_a_score(change):
    with pytest.raises(ValueError, match="only has saved goals"):
        TopGoal(replace(event(), **change), 1, REPLAY_ID, "https://example/replay", NOW, 1)


NAMES = {player.account: player.name for player in LISTED}
IN_GAME = ReplayPlayer("k", "smurf", "blue", "steam", "11", "")


def viewed(goal: TopGoal) -> list[tuple[str, bool]]:
    return [(player.name, player.pov) for player in scorer_view(goal, NAMES)]


def test_the_scorer_is_the_pov_and_everyone_has_their_listed_name():
    goal = replace(top_goal(scorer=IN_GAME), recorded=DARK, players=(
        MatchPlayer("smurf", "blue", platform="steam", platform_id="11"),
        MatchPlayer("dk", "orange", pov=True, platform="epic", platform_id="ABcd"),
        MatchPlayer("stranger", "orange", platform="steam", platform_id="5"),
    ))

    assert viewed(goal) == [("Zen", True), ("Dark", False), ("stranger", False)]
    # Even once no video has the match.
    assert viewed(replace(goal, recorded=None)) == viewed(goal)


def test_a_scorer_without_a_known_account_is_found_by_a_unique_name_on_their_team():
    goal = replace(top_goal(scorer=IN_GAME), recorded=DARK, players=(
        MatchPlayer("smurf", "orange"), MatchPlayer("smurf", "blue"), MatchPlayer("dk", "orange", pov=True)))
    assert viewed(goal) == [("smurf", False), ("Zen", True), ("Dark", False)]

    twins = replace(goal, players=(MatchPlayer("smurf", "blue"), MatchPlayer("smurf", "blue")))
    assert viewed(twins) == [("smurf", False), ("smurf", False)]


def test_a_recorded_scorer_of_a_platform_whose_ids_the_game_lacks_has_their_listed_name():
    scorer = ReplayPlayer("k", "sny", "blue", "ps4", "", "")
    goal = replace(top_goal(scorer=scorer, by_recorded_player=True), recorded=SONY,
                   players=(MatchPlayer("sny", "blue", pov=True), MatchPlayer("rival", "orange")))

    assert viewed(goal) == [("Sony", True), ("rival", False)]


def test_an_unlisted_scorer_keeps_the_name_the_game_shows():
    goal = replace(top_goal(), players=(MatchPlayer("someone", "blue", platform="steam", platform_id="99"),))

    assert viewed(goal) == [("someone", True)]


def test_a_top_is_edited_only_if_its_video_shows_every_goal_with_a_place():
    shown, not_shown = replace(top_goal(), start_seconds=0.0), top_goal(event_id=2)

    assert Top(1, 1, 1, (shown,), (not_shown,), "top-1.mp4").edited
    assert not Top(1, 1, 1, (shown,)).edited
    assert not Top(1, 1, 2, (shown, not_shown), (), "top-1.mp4").edited
