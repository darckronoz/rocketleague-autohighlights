import pytest

from segments import Segment, goal_segment, still_seconds
from video_log import FrameTick


def test_a_segment_is_the_seconds_around_its_goal():
    assert goal_segment(100, before=27, after=3, replay_start=11) == Segment(73, 103, 1.0)


def test_a_goal_soon_after_the_start_has_less_before_it():
    assert goal_segment(30, before=27, after=3, replay_start=11) == Segment(11, 33)


@pytest.mark.parametrize(("speed", "seconds"), [(1.0, 45), (0.5, 60)])
def test_a_slower_segment_may_take_longer(speed, seconds):
    assert Segment(10, 25, speed).max_seconds == seconds


def test_tells_how_long_the_video_shows_the_paused_end():
    ticks = [FrameTick(10.0, 5), FrameTick(10.1, 6), FrameTick(10.2, 6), FrameTick(11.0, 6)]

    assert still_seconds(ticks, stopped_at=10.6) == 0.5
