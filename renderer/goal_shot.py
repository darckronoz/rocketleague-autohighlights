"""How a goal was scored, from the AutoHighlights plugin's cars log: on the ground, off a wall or in the air, how high,
and after how many flip resets. Its points come from that."""

import csv
import io
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from autohighlights_common.highlights import GoalScore, ShotSurface

from errors import CaptureProblem
from events import GoalEvent

LOG_COLUMNS = ["unix_seconds", "frame", "ball_x", "ball_y", "ball_z"]
CAR_FIELDS = ["x", "y", "z", "on_wall", "wheels", "world_wheels", "dodging", "last_touch_frame", "touches"]
# With this many wheels on something, the game gives the car its flip back.
RESET_WHEELS = 3
# The wheels can only be on the ball if the car's center is this near the ball's, in Unreal units: the ball's radius is
# 93 and the longest car is 65 from its center to its front. Farther, they are on another car.
MAX_BALL_DISTANCE = 200.0
# The wheels may lose and find the ball again as it rolls over them. Contacts nearer than this are the same one.
SAME_CONTACT_SECONDS = 0.25
# A touch this soon after the wheels leave the ball is still the one that gave the reset, unless the car flips into it.
SAME_TOUCH_SECONDS = 0.15
GROUND_POINTS = 1
AERIAL_POINTS = 2


@dataclass(frozen=True)
class CarSample:
    """A player's car on one frame the game drew. `wheels` is how many wheels are on anything, the ball included,
    `world_wheels` how many are on the arena. `last_touch_frame` goes up while the car touches the ball, and `touches`
    with each touch, a few frames later. Each misses some touches, and `touches` stays at 0 in some replays."""

    unix_seconds: float
    frame: int
    height: float
    # None while there is no ball in play.
    ball_distance: float | None
    on_wall: bool
    wheels: int
    world_wheels: int
    dodging: bool
    last_touch_frame: int
    touches: int

    @property
    def surface(self) -> ShotSurface:
        if not self.world_wheels:
            return ShotSurface.AIR
        return ShotSurface.WALL if self.on_wall else ShotSurface.GROUND

    def touched_since(self, before: Self) -> bool:
        return self.last_touch_frame > before.last_touch_frame or self.touches > before.touches

    @property
    def wheels_on_ball(self) -> bool:
        return (self.wheels >= RESET_WHEELS and not self.world_wheels
                and self.ball_distance is not None and self.ball_distance <= MAX_BALL_DISTANCE)


@dataclass(frozen=True)
class GoalShot:
    """The scorer's last touch before a goal: the replay frame, what their car was on, and how high its center was, in
    Unreal units. `resets` is how many flip resets they got since they last were on the arena and before that touch."""

    frame: int
    surface: ShotSurface
    height: float
    resets: int


def read_cars_log(log: str, player_key: str, stopped_at: float) -> list[CarSample]:
    """The samples of a player's car in the plugin's cars log, without those where it is out of play. The log must go
    on past `stopped_at`, the unix time OBS was asked to stop recording. Raises CaptureProblem if it doesn't, as when it
    is cut off or from an earlier render, if it is malformed, or if the player isn't in it."""
    header, *rows = csv.reader(io.StringIO(log))
    names = LOG_COLUMNS + [f"{player_key}:{field}" for field in CAR_FIELDS]
    missing = [name for name in names if name not in header]
    if missing:
        raise CaptureProblem(f"The cars log has no {', '.join(missing)}.")
    columns = [header.index(name) for name in names]
    samples = []
    for line, row in enumerate(rows, start=2):
        try:
            sample = parse_sample([row[column] for column in columns])
        except (ValueError, IndexError):
            raise CaptureProblem(f"Cars log line {line} is not a sample.") from None
        if sample is not None:
            samples.append(sample)
    ended_at = float(rows[-1][0]) if rows else -math.inf
    if not ended_at >= stopped_at:
        raise CaptureProblem("The cars log ends before the recording did.")
    return samples


def parse_sample(values: Sequence[str]) -> CarSample | None:
    """The sample in the values of LOG_COLUMNS and CAR_FIELDS, or None if the car is out of play."""
    seconds, frame, *ball = values[:len(LOG_COLUMNS)]
    *location, on_wall, wheels, world_wheels, dodging, last_touch, touches = values[len(LOG_COLUMNS):]
    if not any(location):
        return None
    center = [float(value) for value in location]
    distance = math.dist(center, [float(value) for value in ball]) if any(ball) else None
    if not all(map(math.isfinite, (float(seconds), *center, distance or 0.0))):
        raise ValueError("Not a finite number.")
    return CarSample(float(seconds), int(frame), center[2], distance, on_wall == "1", int(wheels), int(world_wheels),
                     dodging == "1", int(last_touch), int(touches))


def reset_times(samples: Sequence[CarSample]) -> list[float]:
    """When each flip reset ends: the last time its wheels were on the ball."""
    ends: list[float] = []
    for sample in samples:
        if not sample.wheels_on_ball:
            continue
        if ends and sample.unix_seconds - ends[-1] <= SAME_CONTACT_SECONDS:
            ends[-1] = sample.unix_seconds
        else:
            ends.append(sample.unix_seconds)
    return ends


def until_last_touch(samples: Sequence[CarSample], goal_frame: int,
                     previous_goal_frame: int = -1) -> Sequence[CarSample]:
    """The samples from the previous goal to the player's last touch before the goal of `goal_frame`, which is the last
    one. Empty if they have no touch since the previous goal, so a touch the game missed never gives the goal another
    play's."""
    before = [sample for sample in samples if previous_goal_frame < sample.frame <= goal_frame]
    touch = next((index for index in range(len(before) - 1, 0, -1)
                  if before[index].touched_since(before[index - 1])), None)
    return [] if touch is None else before[:touch + 1]


def goal_shot(samples: Sequence[CarSample], goal_frame: int, previous_goal_frame: int = -1) -> GoalShot:
    """How the player of `samples` scored the goal of `goal_frame`. Raises CaptureProblem if the samples have no touch
    of theirs since the previous goal."""
    play = until_last_touch(samples, goal_frame, previous_goal_frame)
    if not play:
        raise CaptureProblem(f"The cars log has no touch by the scorer before the goal at frame {goal_frame}.")
    hit = play[-1]
    takeoff = next((index for index in range(len(play) - 1, -1, -1) if play[index].world_wheels), -1) + 1
    flight = play[takeoff:]

    def used(reset_end: float) -> bool:
        """Whether the last touch came after the reset, not with it."""
        return hit.unix_seconds - reset_end > SAME_TOUCH_SECONDS or any(
            sample.dodging for sample in flight if sample.unix_seconds > reset_end)

    resets = [end for end in reset_times(flight) if used(end)]
    return GoalShot(hit.frame, hit.surface, round(hit.height, 1), len(resets))


def goal_points(shot: GoalShot, min_aerial_height: float) -> int:
    """A flip reset only happens in the air, so it makes the goal an aerial at any height."""
    if shot.resets:
        return AERIAL_POINTS + shot.resets
    aerial = shot.surface == ShotSurface.AIR and shot.height >= min_aerial_height
    return AERIAL_POINTS if aerial else GROUND_POINTS


def score_goals(goals: Sequence[GoalEvent], log: str, stopped_at: float,
                min_aerial_height: float) -> dict[int, GoalScore | CaptureProblem]:
    """The score of each of the render's goals, or why it can't be told, by the goal's order. `log` is the render's cars
    log, and `goals` all its goals, in the order they were scored."""
    cars: dict[str, list[CarSample]] = {}
    scores: dict[int, GoalScore | CaptureProblem] = {}
    previous_goal_frame = -1
    for event in goals:
        try:
            if event.scorer.player is None:
                raise CaptureProblem(f"The scorer isn't known: {event.scorer.match}.")
            key = event.scorer.player.key
            if key not in cars:
                cars[key] = read_cars_log(log, key, stopped_at)
            shot = goal_shot(cars[key], event.goal.frame, previous_goal_frame)
            scores[event.order] = GoalScore(shot.surface, shot.height, shot.resets,
                                            goal_points(shot, min_aerial_height))
        except CaptureProblem as problem:
            scores[event.order] = problem
        previous_goal_frame = event.goal.frame
    return scores
