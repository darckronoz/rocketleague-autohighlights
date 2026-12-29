"""The two clips a "Top 20 goals" video shows of a goal: what to record of the replay for each one, and what to show of
the recording."""

import csv
import io
import math
from collections.abc import Sequence
from dataclasses import dataclass

from autohighlights_common.settings import TopSettings
from autohighlights_common.tops import ClipView, TopClip

from errors import CaptureProblem
from goal_shot import read_cars_log, until_last_touch
from segments import SLOW_SPEED, Clip, Segment, goal_segment

# The game shows its REPLAY overlay 3.01 s after a goal.
SECONDS_AFTER = 2.9
# After a jump, the director camera needs a few seconds of play to find the action, so this much is recorded before what
# is shown.
DIRECTOR_RUN_UP_SECONDS = 12.0
# Before a kickoff the ball waits on the centre spot, within this many Unreal units of it, for about 4 s in which no car
# moves. A ball there for less than this long is only passing by.
CENTRE_SPOT_RADIUS = 1.0
MIN_WAIT_SECONDS = 1.0
# The ball's center is about 93 high on the ground.
MAX_WAITING_BALL_HEIGHT = 110.0
# A car this far from where it waited has started to move.
MOVED_DISTANCE = 5.0


@dataclass(frozen=True)
class ClipPlan:
    """What to record for a clip of a goal, and the time to show it from, in seconds of the replay's clock."""

    segment: Segment
    goal_seconds: float
    shown_from: float


def scorer_plan(goal_seconds: float, replay_start: float, settings: TopSettings) -> ClipPlan:
    """The scorer's view of the goal at `goal_seconds` of the replay's clock."""
    segment = goal_segment(goal_seconds, settings.seconds_before, SECONDS_AFTER, replay_start)
    return ClipPlan(segment, goal_seconds, segment.start)


def replay_plan(goal_seconds: float, replay_start: float, scorer_clip: TopClip, settings: TopSettings) -> ClipPlan:
    """The replay of the goal: from before the scorer's last hit, slow around it and around the goal. If `scorer_clip`,
    their view of the goal, has no hit, all of it counts from the goal. It never starts before that view does, so
    neither before the last kickoff."""
    # The scorer's view is at normal speed, so its seconds are the clock's.
    first = max(goal_seconds + scorer_clip.start_to_end - scorer_clip.goal_to_end, replay_start)
    moments = [goal_seconds]
    if scorer_clip.hit_to_end is not None:
        moments.insert(0, goal_seconds + scorer_clip.hit_to_end - scorer_clip.goal_to_end)
    shown_from = max(moments[0] - settings.replay_seconds_before_hit, first)
    slow: list[tuple[float, float]] = []
    for moment in moments:
        start, end = max(moment - settings.slow_seconds_around, shown_from), moment + settings.slow_seconds_around
        if slow and start <= slow[-1][1]:
            start = slow.pop()[0]
        slow.append((start, end))
    segment = Segment(max(shown_from - DIRECTOR_RUN_UP_SECONDS, replay_start), goal_seconds + SECONDS_AFTER,
                      tuple(slow))
    return ClipPlan(segment, goal_seconds, shown_from)


def clip_seconds(view: ClipView, settings: TopSettings) -> float:
    """How long the recording of a clip lasts, at most."""
    shown = settings.seconds_before + SECONDS_AFTER
    if view is ClipView.PLAYER:
        return shown
    slow = 4 * settings.slow_seconds_around
    return DIRECTOR_RUN_UP_SECONDS + shown + slow / SLOW_SPEED - slow


def clip_window(plan: ClipPlan, clip: Clip, kickoff: float | None = None) -> tuple[float, float, float]:
    """Where the clip starts, has its goal and stops, in seconds counted back from the end of its video. It starts at
    the last kickoff before the goal, as unix time, if given. Raises CaptureProblem if the goal can't be timed."""
    goal = clip.goal.seconds_to_end
    if goal is None:
        raise CaptureProblem(f"The goal can't be timed: {clip.goal.reason}")
    segment, first = plan.segment, clip.ticks[0].unix_seconds - clip.stopped_at
    start = goal - segment.video_seconds(plan.shown_from, plan.goal_seconds)
    if kickoff is not None:
        start = max(start, kickoff - clip.stopped_at)
    start = max(start, first)
    stop = min(goal + segment.video_seconds(plan.goal_seconds, segment.end), -clip.still_seconds, 0.0)
    if not start < goal < stop:
        raise CaptureProblem(f"The clip doesn't show its goal: it goes from {start:.2f} to {stop:.2f} s, with the goal "
                             f"at {goal:.2f} s.")
    return round(start, 4), goal, round(stop, 4)


def scorer_hit(cars_log: str, scorer_key: str, clip: Clip, goal_frame: int, previous_goal_frame: int) -> float | None:
    """When the scorer last hit the ball in the clip of their view, in seconds counted back from the end of its video,
    or None if the plugin's cars log has no touch of theirs since the previous goal, as the game misses some. Raises
    CaptureProblem if the log can't be read."""
    play = until_last_touch(read_cars_log(cars_log, scorer_key, clip.stopped_at), goal_frame, previous_goal_frame)
    if not play:
        return None
    # A hit on the goal's own frame may be logged a moment after the frame first shows.
    return min(round(play[-1].unix_seconds - clip.stopped_at, 4), clip.goal.seconds_to_end)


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
