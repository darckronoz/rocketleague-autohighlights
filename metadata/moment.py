"""Pick the thumbnail's moment from the POV timeline the renderer saved next to the render: the POV player in the air,
with the ball in front of their car, just before they hit it. If that never happens, the same on the ground."""

import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from errors import MetadataFailed
from framing import CROP, in_view

# The renderer saves the timeline next to the render as <ballchasing_id><POV_SUFFIX>.
POV_SUFFIX = ".pov.csv"
COLUMNS = [
    "seconds_to_end",
    "car_x", "car_y", "car_z", "car_pitch", "car_yaw", "car_roll", "car_on_ground", "car_on_wall",
    "ball_x", "ball_y", "ball_z",
    "camera_x", "camera_y", "camera_z", "camera_pitch", "camera_yaw", "camera_roll", "camera_fov",
]
CAR_COLUMNS = slice(1, 9)
BALL_COLUMNS = slice(9, 12)
CAMERA_COLUMNS = slice(12, 19)
RENDER_AGAIN = "Set the match back to 'downloaded' to render it again."
# Rotations are in UnrealRot: 65536 per turn.
RADIANS_PER_UNREAL_ROTATION = 2 * math.pi / 65536

# Distances are in Unreal units, between the centres of the car and the ball, whose radius is 93.
# A hit: the car comes this close to the ball.
CONTACT_DISTANCE = 220
# The moment comes at most this long before the hit.
HIT_WINDOW_SECONDS = 0.5
MIN_BALL_DISTANCE = 200
MAX_BALL_DISTANCE = 900
# In front of the car: at most this angle off the direction its nose points.
MAX_FRONT_DEGREES = 40
# In the air: off the ground and the walls, and this high. A car on the ground is about 17 high.
MIN_AIR_HEIGHT = 300
# On the thumbnail, the ball and the car are at least this far apart, as a fraction of its width, so the car does not
# hide the ball.
MIN_SCREEN_GAP = 0.08


@dataclass(frozen=True)
class Vector:
    x: float
    y: float
    z: float

    def __sub__(self, other: "Vector") -> "Vector":
        return Vector(self.x - other.x, self.y - other.y, self.z - other.z)

    def dot(self, other: "Vector") -> float:
        return self.x * other.x + self.y * other.y + self.z * other.z

    def length(self) -> float:
        return math.sqrt(self.dot(self))


@dataclass(frozen=True)
class Rotation:
    """In UnrealRot."""

    pitch: float
    yaw: float
    roll: float

    def axes(self) -> tuple[Vector, Vector, Vector]:
        """The directions forward, right and up, as Unreal's rotation matrix gives them."""
        sp, cp = math.sin(self.pitch * RADIANS_PER_UNREAL_ROTATION), math.cos(self.pitch * RADIANS_PER_UNREAL_ROTATION)
        sy, cy = math.sin(self.yaw * RADIANS_PER_UNREAL_ROTATION), math.cos(self.yaw * RADIANS_PER_UNREAL_ROTATION)
        sr, cr = math.sin(self.roll * RADIANS_PER_UNREAL_ROTATION), math.cos(self.roll * RADIANS_PER_UNREAL_ROTATION)
        return (
            Vector(cp * cy, cp * sy, sp),
            Vector(sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp),
            Vector(-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp),
        )


@dataclass(frozen=True)
class Camera:
    location: Vector
    rotation: Rotation
    # Horizontal, in degrees.
    fov: float

    def project(self, point: Vector, aspect: float) -> tuple[float, float] | None:
        """Where `point` shows in a frame whose width is `aspect` times its height, as fractions of the frame's width
        and height from its top-left corner. None if it is behind the camera."""
        forward, right, up = self.rotation.axes()
        offset = point - self.location
        depth = offset.dot(forward)
        if depth <= 0:
            return None
        half_width = depth * math.tan(math.radians(self.fov) / 2)
        return 0.5 + 0.5 * offset.dot(right) / half_width, 0.5 - 0.5 * offset.dot(up) * aspect / half_width


@dataclass(frozen=True)
class Car:
    location: Vector
    rotation: Rotation
    on_ground: bool
    on_wall: bool

    @property
    def airborne(self) -> bool:
        return not self.on_ground and not self.on_wall and self.location.z >= MIN_AIR_HEIGHT


@dataclass(frozen=True)
class Sample:
    """The POV player's car, the ball and the camera on one frame the game drew. The car is None while it is out of
    play, and the ball while there is no ball in play."""

    # From the start of the video.
    seconds: float
    car: Car | None
    ball: Vector | None
    camera: Camera | None


@dataclass(frozen=True)
class Moment:
    # From the start of the video.
    seconds: float
    aerial: bool


def read_pov_timeline(path: Path, video_seconds: float) -> list[Sample]:
    """The timeline the renderer saved at `path` for a render `video_seconds` long. Its times are counted back from
    the end of the render."""
    try:
        with path.open(newline="", encoding="utf-8") as file:
            rows = list(csv.reader(file))
    except FileNotFoundError:
        raise MetadataFailed(f"{path.name} not found: the match was rendered before the renderer saved the POV log, "
                             f"which the thumbnail needs. {RENDER_AGAIN}") from None
    if len(rows) < 2:
        raise MetadataFailed(f"{path.name} has no POV samples. {RENDER_AGAIN}")
    header, *rows = rows
    if header != COLUMNS:
        raise MetadataFailed(f"{path.name} does not have the POV log's columns: {header}. {RENDER_AGAIN}")
    samples = []
    for line, row in enumerate(rows, start=2):
        try:
            samples.append(parse_sample(row, video_seconds))
        except ValueError:
            raise MetadataFailed(f"{path.name} line {line} is not a POV sample: {row}. {RENDER_AGAIN}") from None
    return samples


def parse_sample(row: Sequence[str], video_seconds: float) -> Sample:
    if len(row) != len(COLUMNS):
        raise ValueError(f"{len(row)} columns")
    car, ball, camera = numbers(row[CAR_COLUMNS]), numbers(row[BALL_COLUMNS]), numbers(row[CAMERA_COLUMNS])
    return Sample(
        seconds=video_seconds + float(row[0]),
        car=Car(Vector(*car[0:3]), Rotation(*car[3:6]), car[6] == 1, car[7] == 1) if car else None,
        ball=Vector(*ball) if ball else None,
        camera=Camera(Vector(*camera[0:3]), Rotation(*camera[3:6]), camera[6]) if camera else None,
    )


def numbers(values: Sequence[str]) -> list[float] | None:
    """The values as numbers, or None if they are all empty. Some empty and some not raises ValueError."""
    if not any(values):
        return None
    return [float(value) for value in values]


def pick_moment(samples: Sequence[Sample], video_seconds: float, aspect: float) -> Moment:
    """The moment for the thumbnail of a video `video_seconds` long whose width is `aspect` times its height.

    Among the moments that frame a hit, the POV player in the air with the car as high as it gets, then the ball
    nearest. If they never are in the air, the same on the ground or a wall.
    """
    framed = [
        sample for sample, hit_at in zip(samples, next_hits(samples))
        if 0 <= sample.seconds < video_seconds and hit_at - sample.seconds <= HIT_WINDOW_SECONDS
        and frames_the_ball(sample, aspect)
    ]
    aerial = [sample for sample in framed if sample.car.airborne]
    best = max(aerial or framed, key=lambda sample: (sample.car.location.z, -ball_distance(sample)), default=None)
    if best is None:
        raise MetadataFailed("The POV player never hits the ball with it in front of their car and in the thumbnail.")
    return Moment(best.seconds, best.car.airborne)


def ball_distance(sample: Sample) -> float:
    return (sample.ball - sample.car.location).length()


def next_hits(samples: Sequence[Sample]) -> list[float]:
    """For each sample, the time of the first sample from it on where the car hits the ball, or infinity."""
    hits, next_hit = [], math.inf
    for sample in reversed(samples):
        if sample.car and sample.ball and ball_distance(sample) <= CONTACT_DISTANCE:
            next_hit = sample.seconds
        hits.append(next_hit)
    return hits[::-1]


def frames_the_ball(sample: Sample, aspect: float) -> bool:
    """Whether the ball is near and in front of the car, and both show on the thumbnail without one hiding the other."""
    car, ball, camera = sample.car, sample.ball, sample.camera
    if car is None or ball is None or camera is None:
        return False
    to_ball = ball - car.location
    distance = to_ball.length()
    if not MIN_BALL_DISTANCE <= distance <= MAX_BALL_DISTANCE:
        return False
    if to_ball.dot(car.rotation.axes()[0]) < distance * math.cos(math.radians(MAX_FRONT_DEGREES)):
        return False
    car_at, ball_at = camera.project(car.location, aspect), camera.project(ball, aspect)
    if car_at is None or ball_at is None or not in_view(*car_at) or not in_view(*ball_at):
        return False
    # In thumbnail widths: the thumbnail is as many times wider than tall as the frame.
    gap = math.hypot((ball_at[0] - car_at[0]) / CROP.width, (ball_at[1] - car_at[1]) / CROP.height / aspect)
    return gap >= MIN_SCREEN_GAP
