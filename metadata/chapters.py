"""The chapters YouTube makes of a top's goals. As its help said in December 2026, it takes them from the times in the
description if the first one is 0:00, there are at least 3 (MIN_CHAPTERS), they go up, and each chapter lasts 10 s or
more (https://support.google.com/youtube/answer/9884579)."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from match_list import shown_second

MIN_CHAPTER_SECONDS = 10


@dataclass(frozen=True)
class Chapter:
    """The goals `first` to `last` of the video, counted from 0 in the order they play, both included."""

    first: int
    last: int


def chapters(starts: Sequence[float], end: float) -> list[Chapter]:
    """The chapters of a video whose goals start at `starts`, in the order they play, the last one until `end`: one per goal,
    but a goal too short for a chapter shares that of the next one, or of the one before if none is left. Measured with
    the whole seconds the description shows, as YouTube reads them."""
    shown = [shown_second(start) for start in starts]
    ends = [*shown[1:], math.floor(round(end, 3))]
    made: list[Chapter] = []
    first = 0
    for goal, goal_end in enumerate(ends):
        if goal_end - shown[first] >= MIN_CHAPTER_SECONDS:
            made.append(Chapter(first, goal))
            first = goal + 1
    if first < len(shown):
        # The last goals are too short together.
        made.append(Chapter(made.pop().first if made else first, len(shown) - 1))
    return made
