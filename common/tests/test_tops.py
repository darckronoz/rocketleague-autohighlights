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
from autohighlights_common.matches import Player
from autohighlights_common.tops import TopGoal, best_goals_first, popularity_of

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
