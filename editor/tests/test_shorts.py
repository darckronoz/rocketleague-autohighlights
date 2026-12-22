"""Which goals a match's short shows, and where each play starts and ends."""

from fractions import Fraction
from itertools import count

import pytest

from autohighlights_common.highlights import (
    CaptureState,
    FrameTimeStatus,
    MatchGoals,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    ShortLayout,
    ShortPick,
    SkipReason,
)
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings

from shorts import LENGTH_MARGIN_SECONDS, MatchSource, pick_plays, short_fps, spread

# 12 s before each goal and 3 s after, at least 5 s of build-up, 7 s after the previous goal, 30 to 60 s.
SETTINGS = example_settings(EditorJobSettings).shorts
FPS = Fraction(60)
RENDER_SECONDS = 300.0
TOM = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")
RIVAL = ReplayPlayer("Steam|2|0", "Rival", "orange", "steam", "2", "")
EVENT_IDS = count(1)


def goal(at: float | None, ours: bool = True, status: FrameTimeStatus = FrameTimeStatus.OK) -> ReplayEvent:
    """A goal shown `at` seconds into a render RENDER_SECONDS long: tom's, the recorded player's, unless not `ours`.
    Its order in its match is set by `match`."""
    scorer = TOM if ours else RIVAL
    timed = status == FrameTimeStatus.OK
    return ReplayEvent(0, 0, scorer.name, scorer.team, ScorerMatch.RESOLVED, scorer, ours, status,
                       at - RENDER_SECONDS if timed else None, None if timed else "Not timed.", id=next(EVENT_IDS))


def match(*goals: ReplayEvent, state: CaptureState = CaptureState.COMPLETE) -> MatchSource:
    numbered = tuple(ReplayEvent(**{**vars(each), "order": order}) for order, each in enumerate(goals, start=1))
    return MatchSource(RENDER_SECONDS, MatchGoals(1, state, numbered if state == CaptureState.COMPLETE else (),
                                                  "No frames log." if state == CaptureState.PROBLEM else None))


def windows(pick: ShortPick) -> list[tuple[float, float, float]]:
    """Each play's start, goal and end, rounded to the millisecond."""
    return [(round(play.start_seconds, 3), round(play.goal_seconds, 3), round(play.end_seconds, 3))
            for play in pick.plays]


def frames(pick: ShortPick) -> int:
    """How many frames the short lasts, each play's start and end checked to be on its frame grid."""
    total = 0
    for play in pick.plays:
        start, end = play.start_seconds * FPS, play.end_seconds * FPS
        assert start == pytest.approx(round(start), abs=1e-6) and end == pytest.approx(round(end), abs=1e-6)
        assert 0 <= play.start_seconds < play.goal_seconds < play.end_seconds <= RENDER_SECONDS
        total += round(end) - round(start)
    return total


def picked(source: MatchSource, settings=SETTINGS) -> ShortPick:
    pick = pick_plays(source, settings, FPS)
    if pick.plays:
        assert pick.layout == ShortLayout.BLURRED_BACKGROUND
        assert settings.min_seconds * FPS <= frames(pick) <= (settings.max_seconds - LENGTH_MARGIN_SECONDS) * FPS
    return pick


def test_plays_follow_the_order_the_goals_were_scored_in():
    first, second = goal(100), goal(200)

    assert [play.event_id for play in picked(match(first, second)).plays] == [first.id, second.id]


def test_a_play_shows_its_goal_with_the_default_window_around_it():
    assert windows(picked(match(goal(100), goal(200)))) == [(88.0, 100.0, 103.0), (188.0, 200.0, 203.0)]


def test_a_play_is_trimmed_to_its_render():
    pick = picked(match(goal(5), goal(150), goal(299.5)))

    assert windows(pick) == [(0.0, 5.0, 8.0), (138.0, 150.0, 153.0), (287.5, 299.5, 300.0)]


def test_a_goal_at_the_very_end_of_its_render_makes_no_play():
    assert picked(match(goal(100), goal(200), goal(RENDER_SECONDS))).plays[-1].goal_seconds == 200


def test_a_play_ends_before_the_next_goal():
    pick = picked(match(goal(100), goal(102, ours=False), goal(200)))

    # 14 s and 15 s: each build-up gets half the missing second.
    assert windows(pick) == [(87.5, 100.0, 102.0), (187.5, 200.0, 203.0)]


def test_a_play_starts_after_the_previous_goal_and_its_kickoff_and_leaves_the_rest_of_the_build_up_to_the_others():
    pick = picked(match(goal(100, ours=False), goal(110), goal(200)))

    assert windows(pick) == [(107.0, 110.0, 113.0), (179.0, 200.0, 203.0)]


def test_plays_never_overlap_even_with_no_gap_after_a_goal():
    settings = SETTINGS.model_copy(update={"previous_goal_gap_seconds": 0.0})

    pick = picked(match(goal(100), goal(104)), settings=settings)

    assert windows(pick) == [(77.0, 100.0, 103.0), (103.0, 104.0, 107.0)]


def test_a_goal_next_to_one_whose_time_is_unknown_is_left_out():
    unknown = goal(None, ours=False, status=FrameTimeStatus.UNAVAILABLE)

    pick = picked(match(unknown, goal(110), goal(200), goal(250), unknown, goal(280)))

    assert [play.goal_seconds for play in pick.plays] == [200]


def test_a_goal_after_one_before_the_recording_is_only_limited_by_the_render_s_start():
    pick = picked(match(goal(None, status=FrameTimeStatus.OUTSIDE_SPAN), goal(5), goal(150), goal(250)))

    assert windows(pick)[0] == (0.0, 5.0, 8.0)


@pytest.mark.parametrize("status", [FrameTimeStatus.UNAVAILABLE, FrameTimeStatus.OUTSIDE_SPAN])
def test_a_goal_of_the_player_without_a_time_makes_no_play(status):
    pick = picked(match(goal(150), goal(250), goal(270), goal(None, status=status)))

    assert [play.goal_seconds for play in pick.plays] == ([150, 250] if status == FrameTimeStatus.UNAVAILABLE
                                                          else [150, 250, 270])


def test_only_the_recorded_player_s_goals_make_plays():
    pick = picked(match(goal(50, ours=False), goal(100), goal(150, ours=False), goal(200)))

    assert [play.goal_seconds for play in pick.plays] == [100, 200]


def test_a_short_too_short_gets_longer_build_ups_evenly_up_to_its_shortest():
    settings = SETTINGS.model_copy(update={"min_seconds": 40})

    assert windows(picked(match(goal(100), goal(200)), settings=settings)) == [
        (83.0, 100.0, 103.0), (183.0, 200.0, 203.0)]


def test_a_single_goal_makes_a_short_of_one_play():
    assert windows(picked(match(goal(100)))) == [(73.0, 100.0, 103.0)]


def test_a_match_whose_goals_cannot_fill_30_s_gets_no_short():
    pick = picked(match(goal(80, ours=False), goal(100)))

    assert pick == ShortPick(skip_reason=SkipReason.UNDER_MIN_LENGTH)


def test_a_short_too_long_gets_shorter_build_ups_evenly():
    pick = picked(match(*(goal(at) for at in (50, 100, 150, 200, 250))))

    assert frames(pick) == (SETTINGS.max_seconds - LENGTH_MARGIN_SECONDS) * FPS
    build_ups = [play.goal_seconds - play.start_seconds for play in pick.plays]
    assert max(build_ups) - min(build_ups) <= 1 / FPS + 1e-9
    assert min(build_ups) >= SETTINGS.min_build_up_seconds


def test_plays_past_60_s_at_their_shortest_are_left_out_from_the_end():
    pick = picked(match(*(goal(at) for at in range(20, 300, 30))))

    # At 5 s before and 3 s after, 7 plays fit in 60 s.
    assert [play.goal_seconds for play in pick.plays] == [20, 50, 80, 110, 140, 170, 200]
    assert min(play.goal_seconds - play.start_seconds for play in pick.plays) >= SETTINGS.min_build_up_seconds


@pytest.mark.parametrize("state", [CaptureState.PROBLEM, CaptureState.UNAVAILABLE])
def test_a_match_without_a_complete_capture_gets_no_short(state):
    assert picked(match(state=state)) == ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS)


@pytest.mark.parametrize("goals", [(), (goal(100, ours=False),), (goal(None, status=FrameTimeStatus.UNAVAILABLE),)])
def test_a_match_without_a_goal_of_its_player_on_its_render_gets_no_short(goals):
    assert picked(match(*goals)) == ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS)


def test_the_same_goals_always_give_the_same_pick():
    source = match(goal(100, ours=False), goal(110), goal(200), goal(257.123))

    assert picked(source) == picked(source)


@pytest.mark.parametrize("render_fps, expected", [(Fraction(30), 30), (Fraction(60), 60), (Fraction(120), 60)])
def test_the_short_keeps_the_render_s_frame_rate_up_to_the_highest(render_fps, expected):
    assert short_fps(render_fps, SETTINGS) == expected


@pytest.mark.parametrize("rooms, frames, taken", [
    ([10, 10, 10], 9, [3, 3, 3]),
    ([10, 10, 10], 10, [4, 3, 3]),
    ([1, 10, 10], 9, [1, 4, 4]),
    ([0, 5, 5], 10, [0, 5, 5]),
    ([5, 5], 0, [0, 0]),
])
def test_spread_shares_frames_evenly_within_each_room(rooms, frames, taken):
    assert spread(rooms, frames) == taken
