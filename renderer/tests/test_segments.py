import pytest

from segments import Segment, goal_segment, still_seconds
from video_log import FrameTick


def test_a_segment_is_the_seconds_around_its_goal():
    assert goal_segment(100, before=27, after=3, replay_start=11) == Segment(73, 103)


def test_a_goal_soon_after_the_start_has_less_before_it():
    assert goal_segment(30, before=27, after=3, replay_start=11) == Segment(11, 33)


@pytest.mark.parametrize(("replay_start", "segment"), [(11, Segment(95, 103, 99)), (99.5, Segment(99.5, 103, 99.5))])
def test_the_slow_motion_starts_just_before_the_goal(replay_start, segment):
    assert goal_segment(100, before=5, after=3, replay_start=replay_start, slow_before=1) == segment


@pytest.mark.parametrize(("slow_from", "seconds"), [(None, 45), (21, 49), (10, 60)])
def test_a_segment_with_slow_motion_may_take_longer(slow_from, seconds):
    assert Segment(10, 25, slow_from).max_seconds == seconds


def test_tells_how_long_the_video_shows_the_paused_end():
    ticks = [FrameTick(10.0, 5), FrameTick(10.1, 6), FrameTick(10.2, 6), FrameTick(11.0, 6)]

    assert still_seconds(ticks, stopped_at=10.6) == 0.5
