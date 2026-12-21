"""Which goals a video's short shows, and where each play starts and ends."""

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


def match(match_id: int, *goals: ReplayEvent, state: CaptureState = CaptureState.COMPLETE) -> MatchSource:
    numbered = tuple(ReplayEvent(**{**vars(each), "order": order}) for order, each in enumerate(goals, start=1))
    return MatchSource(RENDER_SECONDS, MatchGoals(match_id, state, numbered if state == CaptureState.COMPLETE else (),
                                                  "No frames log." if state == CaptureState.PROBLEM else None))


def windows(pick: ShortPick) -> list[tuple[int, float, float, float]]:
    """Each play's match, start, goal and end, rounded to the millisecond."""
    return [(play.match_id, round(play.start_seconds, 3), round(play.goal_seconds, 3), round(play.end_seconds, 3))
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


def picked(*sources: MatchSource, settings=SETTINGS) -> ShortPick:
    pick = pick_plays(sources, settings, FPS)
    if pick.plays:
        assert pick.layout == ShortLayout.BLURRED_BACKGROUND
        assert settings.min_seconds * FPS <= frames(pick) <= (settings.max_seconds - LENGTH_MARGIN_SECONDS) * FPS
    return pick


def test_plays_follow_the_video_s_order_of_matches_then_the_goals_order():
    first, second = goal(100), goal(200)
    other = goal(50)

    pick = picked(match(2, first, second), match(1, other))

    assert [(play.match_id, play.event_id) for play in pick.plays] == [(2, first.id), (2, second.id), (1, other.id)]


def test_a_play_shows_its_goal_with_the_default_window_around_it():
    assert windows(picked(match(1, goal(100), goal(200)))) == [(1, 88.0, 100.0, 103.0), (1, 188.0, 200.0, 203.0)]


def test_a_play_is_trimmed_to_its_render():
    pick = picked(match(1, goal(5), goal(150), goal(299.5)))

    assert windows(pick) == [(1, 0.0, 5.0, 8.0), (1, 138.0, 150.0, 153.0), (1, 287.5, 299.5, 300.0)]


def test_a_goal_at_the_very_end_of_its_render_makes_no_play():
    assert picked(match(1, goal(100), goal(200), goal(RENDER_SECONDS))).plays[-1].goal_seconds == 200


def test_a_play_ends_before_the_next_goal_of_its_match():
    pick = picked(match(1, goal(100), goal(102, ours=False), goal(200)))

    # 14 s and 15 s: each build-up gets half the missing second.
    assert windows(pick) == [(1, 87.5, 100.0, 102.0), (1, 187.5, 200.0, 203.0)]


def test_a_play_starts_after_the_previous_goal_of_its_match_and_its_kickoff():
    pick = picked(match(1, goal(100, ours=False), goal(110), goal(200)), match(2, goal(105)))

    assert windows(pick) == [(1, 107.0, 110.0, 113.0), (1, 188.0, 200.0, 203.0), (2, 93.0, 105.0, 108.0)]


def test_the_previous_goal_of_another_match_sets_no_limit():
    assert windows(picked(match(1, goal(100), goal(250)), match(2, goal(102))))[2] == (2, 90.0, 102.0, 105.0)


def test_plays_of_one_match_never_overlap_even_with_no_gap_after_a_goal():
    settings = SETTINGS.model_copy(update={"previous_goal_gap_seconds": 0.0})

    pick = picked(match(1, goal(100), goal(104)), settings=settings)

    assert windows(pick) == [(1, 77.0, 100.0, 103.0), (1, 103.0, 104.0, 107.0)]


def test_a_goal_next_to_one_whose_time_is_unknown_is_left_out():
    unknown = goal(None, ours=False, status=FrameTimeStatus.UNAVAILABLE)

    pick = picked(match(1, unknown, goal(110), goal(200), goal(250), unknown, goal(280)))

    assert [play.goal_seconds for play in pick.plays] == [200]


def test_a_goal_after_one_before_the_recording_is_only_limited_by_the_render_s_start():
    pick = picked(match(1, goal(None, status=FrameTimeStatus.OUTSIDE_SPAN), goal(5), goal(150), goal(250)))

    assert windows(pick)[0] == (1, 0.0, 5.0, 8.0)


@pytest.mark.parametrize("status", [FrameTimeStatus.UNAVAILABLE, FrameTimeStatus.OUTSIDE_SPAN])
def test_a_goal_of_the_player_without_a_time_makes_no_play(status):
    pick = picked(match(1, goal(150), goal(250), goal(270), goal(None, status=status)))

    assert [play.goal_seconds for play in pick.plays] == ([150, 250] if status == FrameTimeStatus.UNAVAILABLE
                                                          else [150, 250, 270])


def test_only_the_recorded_player_s_goals_make_plays():
    pick = picked(match(1, goal(50, ours=False), goal(100), goal(150, ours=False), goal(200)))

    assert [play.goal_seconds for play in pick.plays] == [100, 200]


def test_a_short_too_short_gets_longer_build_ups_evenly_up_to_30_s():
    settings = SETTINGS.model_copy(update={"min_seconds": 40})

    assert windows(picked(match(1, goal(100)), match(2, goal(100)), settings=settings)) == [
        (1, 83.0, 100.0, 103.0), (2, 83.0, 100.0, 103.0)]


def test_a_build_up_that_reaches_its_limit_leaves_the_rest_to_the_others():
    pick = picked(match(1, goal(100, ours=False), goal(110)), match(2, goal(200)))

    assert windows(pick) == [(1, 107.0, 110.0, 113.0), (2, 179.0, 200.0, 203.0)]


def test_a_single_goal_makes_a_short_of_one_play():
    assert windows(picked(match(1, goal(100)))) == [(1, 73.0, 100.0, 103.0)]


def test_a_video_whose_goals_cannot_fill_30_s_gets_no_short():
    pick = picked(match(1, goal(80, ours=False), goal(100)))

    assert pick == ShortPick(skip_reason=SkipReason.UNDER_MIN_LENGTH)


def test_a_short_too_long_gets_shorter_build_ups_evenly():
    pick = picked(*(match(match_id, goal(100)) for match_id in range(1, 6)))

    assert frames(pick) == (SETTINGS.max_seconds - LENGTH_MARGIN_SECONDS) * FPS
    build_ups = [play.goal_seconds - play.start_seconds for play in pick.plays]
    assert max(build_ups) - min(build_ups) <= 1 / FPS + 1e-9
    assert min(build_ups) >= SETTINGS.min_build_up_seconds


def test_plays_past_60_s_at_their_shortest_are_left_out_from_the_end():
    sources = [match(match_id, goal(100), goal(200)) for match_id in range(1, 6)]

    pick = picked(*sources)

    # At 5 s before and 3 s after, 7 plays fit in 60 s.
    assert [(play.match_id, play.goal_seconds) for play in pick.plays] == [
        (1, 100), (1, 200), (2, 100), (2, 200), (3, 100), (3, 200), (4, 100)]
    assert min(play.goal_seconds - play.start_seconds for play in pick.plays) >= SETTINGS.min_build_up_seconds


@pytest.mark.parametrize("state", [CaptureState.PROBLEM, CaptureState.UNAVAILABLE])
def test_a_match_without_trustworthy_goals_gives_no_plays_but_the_others_do(state):
    pick = picked(match(1, state=state), match(2, goal(100), goal(200)))

    assert {play.match_id for play in pick.plays} == {2}


def test_a_video_without_a_complete_capture_gets_no_short():
    pick = picked(match(1, state=CaptureState.PROBLEM), match(2, state=CaptureState.UNAVAILABLE))

    assert pick == ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS)


@pytest.mark.parametrize("goals", [(), (goal(100, ours=False),), (goal(None, status=FrameTimeStatus.UNAVAILABLE),)])
def test_a_video_without_a_goal_of_its_player_on_the_video_gets_no_short(goals):
    assert picked(match(1, *goals)) == ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS)


def test_the_same_goals_always_give_the_same_pick():
    sources = (match(1, goal(100, ours=False), goal(110), goal(200)), match(2, goal(57.123)))

    assert picked(*sources) == picked(*sources)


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
