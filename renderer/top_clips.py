"""The two clips a "Top 20 goals" video shows of a goal: what to record of the replay for each one, and what to show of
the recording."""

import csv
import io
import math
from collections.abc import Sequence

from autohighlights_common.settings import TopSettings
from autohighlights_common.tops import ClipView

from errors import CaptureProblem
from segments import SLOW_SPEED, Clip, Segment, goal_segment

# The game shows its REPLAY overlay 3.01 s after a goal.
SECONDS_AFTER = 2.9
# After a jump, the director camera needs a few seconds of play to find the action, so this much before the goal is
# recorded, and its start isn't shown.
DIRECTOR_RUN_UP_SECONDS = 12.0
# Before a kickoff the ball waits on the centre spot, within this many Unreal units of it, for about 4 s in which no car
# moves. A ball there for less than this long is only passing by.
CENTRE_SPOT_RADIUS = 1.0
MIN_WAIT_SECONDS = 1.0
# The ball's center is about 93 high on the ground.
MAX_WAITING_BALL_HEIGHT = 110.0
# A car this far from where it waited has started to move.
MOVED_DISTANCE = 5.0


def clip_segment(view: ClipView, goal_seconds: float, replay_start: float, settings: TopSettings) -> Segment:
    """What to record of the replay for a clip of the goal at `goal_seconds` of its clock."""
    if view is ClipView.PLAYER:
        return goal_segment(goal_seconds, settings.seconds_before, SECONDS_AFTER, replay_start)
    return goal_segment(goal_seconds, DIRECTOR_RUN_UP_SECONDS, SECONDS_AFTER, replay_start,
                        settings.slow_seconds_before)


def clip_seconds(view: ClipView, settings: TopSettings) -> float:
    """How long the recording of a clip lasts, at most."""
    segment = clip_segment(view, 0.0, -math.inf, settings)
    slow = 0.0 if segment.slow_from is None else segment.end - segment.slow_from
    return segment.end - segment.start + slow / SLOW_SPEED - slow


def clip_window(view: ClipView, clip: Clip, cars_log: str | None, goal_frame: int,
                settings: TopSettings) -> tuple[float, float, float]:
    """Where the clip starts, has its goal and stops, in seconds counted back from the end of its video. The one from
    the scorer's view starts at the last kickoff before the goal in `cars_log`, if it shows any. Raises CaptureProblem
    if the goal can't be timed."""
    goal = clip.goal.seconds_to_end
    if goal is None:
        raise CaptureProblem(f"The goal can't be timed: {clip.goal.reason}")
    first = clip.ticks[0].unix_seconds
    if view is ClipView.PLAYER:
        after = SECONDS_AFTER
        start = kickoff_time(cars_log or "", goal_frame, clip.stopped_at) or first
        start_to_end = start - clip.stopped_at
    else:
        after = SECONDS_AFTER / SLOW_SPEED
        normal = settings.replay_seconds_before - settings.slow_seconds_before
        start_to_end = goal - normal - settings.slow_seconds_before / SLOW_SPEED
    start_to_end = max(start_to_end, first - clip.stopped_at)
    stop_to_end = min(goal + after, -clip.still_seconds, 0.0)
    if not start_to_end < goal < stop_to_end:
        raise CaptureProblem(f"The clip doesn't show its goal: it goes from {start_to_end:.2f} to {stop_to_end:.2f} s, "
                             f"with the goal at {goal:.2f} s.")
    return round(start_to_end, 4), goal, round(stop_to_end, 4)


def kickoff_time(cars_log: str, goal_frame: int, stopped_at: float) -> float | None:
    """When the cars started to move at the last kickoff before the goal, as unix time, or None if the log shows none.
    Raises CaptureProblem if the plugin's cars log is malformed or ends before `stopped_at`, as an earlier one does."""
    header, *rows = csv.reader(io.StringIO(cars_log)) if cars_log else [[]]
    try:
        ball = [header.index(f"ball_{axis}") for axis in "xyz"]
        cars = [index for index, name in enumerate(header) if name.endswith(":x")]
        if not rows or float(rows[-1][0]) < stopped_at:
            raise CaptureProblem("The cars log ends before the recording did.")
        kickoff, waiting = None, []
        for row in rows:
            if int(row[1]) >= goal_frame:
                break
            if _ball_waits([row[index] for index in ball]):
                waiting.append(row)
                continue
            kickoff, waiting = _start_of_play(waiting, cars) or kickoff, []
        return _start_of_play(waiting, cars) or kickoff
    except (ValueError, IndexError) as error:
        raise CaptureProblem(f"The cars log can't be read: {error}.") from None


def _ball_waits(ball: Sequence[str]) -> bool:
    if not any(ball):
        return False
    x, y, z = map(float, ball)
    return math.hypot(x, y) <= CENTRE_SPOT_RADIUS and 0 < z <= MAX_WAITING_BALL_HEIGHT


def _start_of_play(waiting: Sequence[Sequence[str]], cars: Sequence[int]) -> float | None:
    """When the first car moved while the ball waited in the rows of `waiting`, or None if that was no kickoff."""
    if not waiting or float(waiting[-1][0]) - float(waiting[0][0]) < MIN_WAIT_SECONDS:
        return None
    spots: dict[int, tuple[float, float]] = {}
    for row in waiting:
        for car in cars:
            if not row[car]:
                continue
            place = float(row[car]), float(row[car + 1])
            if math.dist(place, spots.setdefault(car, place)) > MOVED_DISTANCE:
                return float(row[0])
    return None
