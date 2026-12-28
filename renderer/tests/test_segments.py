import pytest

from segments import Segment, goal_segment, still_seconds
from video_log import FrameTick


def test_a_segment_is_the_seconds_around_its_goal():
    assert goal_segment(100, before=27, after=3, replay_start=11) == Segment(73, 103)


def test_a_goal_soon_after_the_start_has_less_before_it():
    assert goal_segment(30, before=27, after=3, replay_start=11) == Segment(11, 33)


TWO_SLOW = Segment(10, 25, ((12, 14), (20, 21)))


@pytest.mark.parametrize("start, end, seconds", [
    (10, 25, 18), (10, 12, 2), (12, 14, 4), (13, 20.5, 9), (21, 25, 4), (14, 20, 6),
])
def test_slow_motion_makes_the_play_last_longer_in_the_video(start, end, seconds):
    assert TWO_SLOW.video_seconds(start, end) == seconds


@pytest.mark.parametrize("slow, seconds", [((), 45), (((21, 25),), 49), (((12, 14), (20, 21)), 48)])
def test_a_segment_with_slow_motion_may_take_longer(slow, seconds):
    assert Segment(10, 25, slow).max_seconds == seconds


@pytest.mark.parametrize("paused_at, speeds", [
    (10, (1.0, [(12, 0.5), (14, 1.0), (20, 0.5), (21, 1.0)])),
    # A jump that lands in a slow part, or right on its start.
    (12, (0.5, [(14, 1.0), (20, 0.5), (21, 1.0)])),
    (12.2, (0.5, [(14, 1.0), (20, 0.5), (21, 1.0)])),
    (15, (1.0, [(20, 0.5), (21, 1.0)])),
])
def test_only_the_changes_of_speed_still_to_come_are_planned(paused_at, speeds):
    assert TWO_SLOW.speeds_from(paused_at) == speeds


def test_a_segment_without_slow_motion_plays_at_normal_speed():
    assert Segment(10, 25).speeds_from(10) == (1.0, [])


def test_tells_how_long_the_video_shows_the_paused_end():
    ticks = [FrameTick(10.0, 5), FrameTick(10.1, 6), FrameTick(10.2, 6), FrameTick(11.0, 6)]

    assert still_seconds(ticks, stopped_at=10.6) == 0.5
