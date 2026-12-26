import pytest

from segments import Segment, goal_segment


def test_a_segment_is_the_seconds_around_its_goal():
    assert goal_segment(100, before=27, after=3, replay_start=11) == Segment(73, 103, 1.0)


def test_a_goal_soon_after_the_start_has_less_before_it():
    assert goal_segment(30, before=27, after=3, replay_start=11) == Segment(11, 33)


@pytest.mark.parametrize(("speed", "seconds"), [(1.0, 45), (0.5, 60)])
def test_a_slower_segment_may_take_longer(speed, seconds):
    assert Segment(10, 25, speed).max_seconds == seconds
