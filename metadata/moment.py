"""Pick the thumbnail's moment from the POV timeline the renderer saved next to the render: the POV player in the air,
with the ball in front of their car, just before they hit it. If that never happens, the same on the ground."""

import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from autohighlights_common.settings import MomentRules

from errors import MetadataFailed
from framing import Crop, Extent, crop_top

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
RENDER_AGAIN = "Set the match back to 'ready' to download and render it again."
# Rotations are in UnrealRot: 65536 per turn.
RADIANS_PER_UNREAL_ROTATION = 2 * math.pi / 65536

# In Unreal units.
BALL_RADIUS = 93
# Around the car's centre, a sphere that holds what the camera shows of it: about half a car's length.
CAR_RADIUS = 60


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

    def project(self, centre: Vector, radius: float, aspect: float) -> Extent | None:
        """The box a sphere shows in, in a frame whose width is `aspect` times its height. None if it is not all in
        front of the camera."""
        forward, right, up = self.rotation.axes()
        offset = centre - self.location
        depth = offset.dot(forward)
        if depth <= radius:
            return None
        half_width = depth * math.tan(math.radians(self.fov) / 2)
        x = 0.5 + 0.5 * offset.dot(right) / half_width
        y = 0.5 - 0.5 * offset.dot(up) * aspect / half_width
        across = 0.5 * radius / half_width
        down = across * aspect
        return Extent(x - across, y - down, x + across, y + down)


@dataclass(frozen=True)
class Car:
    location: Vector
    rotation: Rotation
    on_ground: bool
    on_wall: bool

    def airborne(self, min_height: float) -> bool:
        """Off the ground and the walls, and at least `min_height` high."""
        return not self.on_ground and not self.on_wall and self.location.z >= min_height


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
    # Where the thumbnail's top is in the frame, as a fraction of its height.
    crop_top: float


def read_pov_timeline(path: Path, video_seconds: float) -> list[Sample]:
    """The timeline the renderer saved at `path` for a render `video_seconds` long. Its times are counted back from
    the end of the render."""
    try:
        with path.open(newline="", encoding="utf-8") as file:
            rows = list(csv.reader(file))
    except FileNotFoundError:
        raise MetadataFailed(f"{path.name} not found: the match was rendered before the renderer saved the POV log, "
                             f"which the thumbnail needs. {RENDER_AGAIN}") from None
    except (UnicodeDecodeError, csv.Error) as error:
        raise MetadataFailed(f"{path.name} is not a UTF-8 CSV file: {error}. {RENDER_AGAIN}") from None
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
    if camera and not 0 < camera[6] < 180:
        raise ValueError(f"camera_fov {camera[6]}")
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


def pick_moment(samples: Sequence[Sample], video_seconds: float, aspect: float, rules: MomentRules,
                crop: Crop) -> Moment:
    """The moment for the thumbnail of a video `video_seconds` long whose width is `aspect` times its height, by
    `rules`, which the thumbnail shows through `crop`.

    Among the moments that frame a hit, the POV player in the air with the car as high as it gets, then the ball
    nearest. If they never are in the air, the same on the ground or a wall.
    """
    framed = [
        (sample, top) for sample, hit_at in zip(samples, next_hits(samples, rules.contact_distance))
        if 0 <= sample.seconds < video_seconds and hit_at - sample.seconds <= rules.hit_window_seconds
        and (top := framing(sample, aspect, rules, crop)) is not None
    ]
    aerial = [(sample, top) for sample, top in framed if sample.car.airborne(rules.min_air_height)]
    best = max(aerial or framed, key=lambda pair: (pair[0].car.location.z, -ball_distance(pair[0])), default=None)
    if best is None:
        raise MetadataFailed("The POV player never hits the ball with it in front of their car and in the thumbnail.")
    sample, top = best
    return Moment(sample.seconds, sample.car.airborne(rules.min_air_height), top)


def ball_distance(sample: Sample) -> float:
    return (sample.ball - sample.car.location).length()


def next_hits(samples: Sequence[Sample], contact_distance: float) -> list[float]:
    """For each sample, the time of the first sample from it on where the car comes within `contact_distance` of the
    ball, or infinity."""
    hits, next_hit = [], math.inf
    for sample in reversed(samples):
        if sample.car and sample.ball and ball_distance(sample) <= contact_distance:
            next_hit = sample.seconds
        hits.append(next_hit)
    return hits[::-1]


def framing(sample: Sample, aspect: float, rules: MomentRules, crop: Crop) -> float | None:
    """If the ball is near and in front of the car, and `crop` can show both whole without the car hiding the ball:
    where its top goes in the frame. Otherwise None."""
    car, ball, camera = sample.car, sample.ball, sample.camera
    if car is None or ball is None or camera is None:
        return None
    to_ball = ball - car.location
    distance = to_ball.length()
    if not rules.min_ball_distance <= distance <= rules.max_ball_distance:
        return None
    if to_ball.dot(car.rotation.axes()[0]) < distance * math.cos(math.radians(rules.max_front_degrees)):
        return None
    car_box, ball_box = camera.project(car.location, CAR_RADIUS, aspect), camera.project(ball, BALL_RADIUS, aspect)
    if car_box is None or ball_box is None or covers(car_box, ball_box, aspect, rules.max_car_over_ball):
        return None
    return crop_top([car_box, ball_box], crop)


def covers(car: Extent, ball: Extent, aspect: float, max_car_over_ball: float) -> bool:
    """Whether the car's box covers more than a sliver of the ball's: their centres are less than the ball's radius
    and `max_car_over_ball` of the car's apart. Measured in frame widths."""
    car_radius, ball_radius = (car.right - car.left) / 2, (ball.right - ball.left) / 2
    across = (ball.left + ball.right - car.left - car.right) / 2
    down = (ball.top + ball.bottom - car.top - car.bottom) / 2 / aspect
    return math.hypot(across, down) < ball_radius + max_car_over_ball * car_radius
