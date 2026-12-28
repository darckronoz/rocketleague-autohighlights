import pytest

from chapters import Chapter, chapters


@pytest.mark.parametrize("starts, end, expected", [
    # Long enough, the last two by exactly 10 s.
    ([0, 30, 40], 50, [(0, 0), (1, 1), (2, 2)]),
    # Short: the first, one in the middle, and two in a row.
    ([0, 5, 30], 60, [(0, 1), (2, 2)]),
    ([0, 30, 39, 60], 90, [(0, 0), (1, 2), (3, 3)]),
    ([0, 30, 34, 38, 60], 90, [(0, 0), (1, 3), (4, 4)]),
    # The last one has no next one: it shares the one before, which may already have several.
    ([0, 30, 60], 69.9, [(0, 0), (1, 2)]),
    ([0, 30, 35, 60], 65, [(0, 0), (1, 3)]),
    ([0, 30, 60, 64], 68, [(0, 0), (1, 3)]),
    # The shown times count, 31 to 40 and then 30 to 40: 9.7 s that show as 9, and 9.1 s that show as 10.
    ([0, 30.2, 39.9, 60], 90, [(0, 0), (1, 2), (3, 3)]),
    ([0, 30.0, 39.1, 60], 90, [(0, 0), (1, 1), (2, 2), (3, 3)]),
    # A video too short for any.
    ([0, 3, 6], 9, [(0, 2)]),
])
def test_a_goal_too_short_for_a_chapter_shares_one(starts, end, expected):
    assert chapters(starts, end) == [Chapter(*each) for each in expected]
