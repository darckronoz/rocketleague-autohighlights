"""The POV timeline and the thumbnail's moment, with made-up flights at the ball.

As in the game's ball cam, the camera follows the car from behind and above, and looks at the ball.
"""

import math

import pytest

from autohighlights_common.settings import MetadataJobSettings, MomentRules
from autohighlights_common.testing import example_settings

from errors import MetadataFailed
from framing import MIN_CROP_TOP, Crop
from moment import (
    COLUMNS,
    Camera,
    Car,
    Moment,
    Rotation,
    Sample,
    Vector,
    pick_moment,
    read_pov_timeline,
)

SETTINGS = example_settings(MetadataJobSettings).metadata

ASPECT = 16 / 9
FOV = 110
VIDEO_SECONDS = 60.0
AIR_HEIGHT = 440
GROUND_HEIGHT = 17
UNREAL_ROTATIONS_PER_RADIAN = 65536 / (2 * math.pi)
# From the car: in front of it, a little above.
IN_FRONT = Vector(400, 0, 60)
# From the car, where the camera follows it.
BEHIND_AND_ABOVE = Vector(-300, 0, 200)
LOOKING_AHEAD = Camera(Vector(0, 0, 0), Rotation(0, 0, 0), 90)


def plus(a: Vector, b: Vector, scale: float = 1) -> Vector:
    return Vector(a.x + b.x * scale, a.y + b.y * scale, a.z + b.z * scale)


def facing(direction: Vector) -> Rotation:
    pitch = math.atan2(direction.z, math.hypot(direction.x, direction.y))
    yaw = math.atan2(direction.y, direction.x)
    return Rotation(pitch * UNREAL_ROTATIONS_PER_RADIAN, yaw * UNREAL_ROTATIONS_PER_RADIAN, 0)


def ball_cam(car: Vector, ball: Vector) -> Camera:
    location = plus(car, BEHIND_AND_ABOVE)
    return Camera(location, facing(ball - location), FOV)


def flight(start: float, *, height: float = AIR_HEIGHT, on_ground: bool = False, ball_from_car: Vector = IN_FRONT,
           rotation: Rotation | None = None, camera: Camera | None = None, reach: float = 0.6) -> list[Sample]:
    """The car flying at the ball, 0.1 s apart: 404 units away, then 303, then `reach` of the way there (a hit)."""
    start_at = Vector(0, 0, height)
    ball = plus(start_at, ball_from_car)
    samples = []
    for index, fraction in enumerate((0, 0.25, reach)):
        location = plus(start_at, ball_from_car, fraction)
        car = Car(location, rotation or facing(ball_from_car), on_ground, False)
        samples.append(Sample(start + index * 0.1, car, ball, camera or ball_cam(location, ball)))
    return samples


def pick(samples: list[Sample], rules: MomentRules = SETTINGS.moment, zoom: float = SETTINGS.zoom) -> Moment:
    return pick_moment(samples, VIDEO_SECONDS, ASPECT, rules, Crop(zoom))


def centre(extent) -> tuple[float, float]:
    return (extent.left + extent.right) / 2, (extent.top + extent.bottom) / 2


def test_projects_a_point_straight_ahead_to_the_centre():
    assert centre(LOOKING_AHEAD.project(Vector(500, 0, 0), 0, ASPECT)) == pytest.approx((0.5, 0.5))


def test_projects_points_to_the_right_and_above():
    right_x, _ = centre(LOOKING_AHEAD.project(Vector(500, 250, 0), 0, ASPECT))
    _, above_y = centre(LOOKING_AHEAD.project(Vector(500, 0, 100), 0, ASPECT))

    # 90 degrees across: half the depth to the right is a quarter of the width.
    assert right_x == pytest.approx(0.75)
    assert above_y == pytest.approx(0.5 - 0.5 * 100 * ASPECT / 500)


def test_projects_a_sphere_to_its_box():
    box = LOOKING_AHEAD.project(Vector(500, 0, 0), 50, ASPECT)

    # Its radius is a tenth of the half width at its depth.
    assert box.right - box.left == pytest.approx(0.1)
    assert box.bottom - box.top == pytest.approx(0.1 * ASPECT)


@pytest.mark.parametrize("point", [Vector(-500, 0, 0), Vector(30, 0, 0)])
def test_projects_nothing_not_all_in_front_of_the_camera(point):
    assert LOOKING_AHEAD.project(point, 50, ASPECT) is None


def test_follows_the_camera_s_yaw_and_pitch():
    left_and_down = Camera(Vector(0, 0, 0), Rotation(-8192, 16384, 0), 90)

    assert centre(left_and_down.project(Vector(0, 500, -500), 0, ASPECT)) == pytest.approx((0.5, 0.5))


def test_picks_the_flight_just_before_the_hit():
    moment = pick(flight(10))

    # The later of the two moments before the hit: the car has climbed towards the ball.
    assert moment.seconds == pytest.approx(10.1)
    assert moment.aerial
    assert MIN_CROP_TOP <= moment.crop_top


def test_prefers_an_aerial_hit_to_a_ground_hit():
    samples = flight(5, height=GROUND_HEIGHT, on_ground=True) + flight(20)

    assert pick(samples).seconds == pytest.approx(20.1)


def test_prefers_the_highest_aerial():
    samples = flight(5) + flight(20, height=900) + flight(40)

    assert pick(samples).seconds == pytest.approx(20.1)


def test_falls_back_to_a_ground_hit():
    moment = pick(flight(5, height=GROUND_HEIGHT, on_ground=True))

    assert moment.seconds == pytest.approx(5.1)
    assert not moment.aerial


def test_a_low_jump_is_not_an_aerial():
    assert not pick(flight(5, height=200)).aerial


def test_takes_the_height_of_an_aerial_from_the_rules():
    rules = SETTINGS.moment.model_copy(update={"min_air_height": 150})

    assert pick(flight(5, height=200), rules).aerial


def test_takes_how_near_a_hit_is_and_how_long_before_it_the_moment_comes_from_the_rules():
    # 251 units from the ball at the end: a hit within 260, which is also the highest moment.
    assert pick(flight(5, reach=0.38), SETTINGS.moment.model_copy(update={"contact_distance": 260})).seconds == (
        pytest.approx(5.2))
    with pytest.raises(MetadataFailed):
        pick(flight(5), SETTINGS.moment.model_copy(update={"hit_window_seconds": 0.05}))


def test_takes_how_near_and_how_far_in_front_the_ball_is_from_the_rules():
    with pytest.raises(MetadataFailed):
        pick(flight(5), SETTINGS.moment.model_copy(update={"min_ball_distance": 410}))
    turned = flight(5, rotation=facing(Vector(400, 200, 60)))
    assert pick(turned).seconds == pytest.approx(5.1)
    with pytest.raises(MetadataFailed):
        pick(turned, SETTINGS.moment.model_copy(update={"max_front_degrees": 10}))


def test_needs_the_car_and_the_ball_in_the_crop_of_the_zoom():
    aside = flight(5, ball_from_car=Vector(400, 250, 60))
    assert pick(aside).seconds == pytest.approx(5.1)
    with pytest.raises(MetadataFailed):
        pick(aside, zoom=3)


def test_needs_a_hit():
    with pytest.raises(MetadataFailed):
        pick(flight(5, reach=0.38))


def test_needs_the_ball_in_front_of_the_car():
    with pytest.raises(MetadataFailed):
        pick(flight(5, rotation=Rotation(0, 32768, 0)))


def test_needs_the_car_and_the_ball_in_the_thumbnail():
    looking_aside = Camera(Vector(-300, 0, AIR_HEIGHT + 200), Rotation(0, 12000, 0), FOV)

    with pytest.raises(MetadataFailed):
        pick(flight(5, camera=looking_aside))


def test_needs_the_ball_clear_of_the_car():
    straight_behind = Camera(Vector(-300, 0, AIR_HEIGHT), Rotation(0, 0, 0), FOV)

    with pytest.raises(MetadataFailed):
        pick(flight(5, camera=straight_behind))


def test_needs_the_moment_in_the_video():
    with pytest.raises(MetadataFailed):
        pick(flight(-1) + flight(VIDEO_SECONDS))


def test_skips_moments_without_the_car_the_ball_or_the_camera():
    first, second, hit = flight(5)
    samples = [Sample(first.seconds, None, first.ball, first.camera), Sample(second.seconds, second.car, None, None), hit]

    with pytest.raises(MetadataFailed):
        pick(samples)


def write_log(path, *rows: str) -> None:
    path.write_text("\n".join([",".join(COLUMNS), *rows]) + "\n", encoding="utf-8")


def test_reads_samples_timed_from_the_start_of_the_video(tmp_path):
    path = tmp_path / "match.pov.csv"
    write_log(
        path,
        "-2.5000,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,110",
        "-1.0000,,,,,,,,,7,8,9,,,,,,,",
    )

    present, missing = read_pov_timeline(path, VIDEO_SECONDS)

    assert present == Sample(
        57.5,
        Car(Vector(1, 2, 3), Rotation(4, 5, 6), on_ground=True, on_wall=False),
        Vector(7, 8, 9),
        Camera(Vector(10, 11, 12), Rotation(13, 14, 15), 110),
    )
    assert missing == Sample(59.0, None, Vector(7, 8, 9), None)


def test_a_missing_timeline_asks_to_render_again(tmp_path):
    with pytest.raises(MetadataFailed, match="rendered before the renderer saved the POV log.*ready"):
        read_pov_timeline(tmp_path / "match.pov.csv", VIDEO_SECONDS)


@pytest.mark.parametrize(("lines", "problem"), [
    ([], "no POV samples"),
    (["seconds_to_end,car_x", "-1.0,2"], "columns"),
    ([",".join(COLUMNS), "-1.0,1,2,,4,5,6,1,0,7,8,9,10,11,12,13,14,15,110"], "line 2"),
    ([",".join(COLUMNS), "-1.0,1,2"], "line 2"),
    ([",".join(COLUMNS), "soon,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,110"], "line 2"),
    ([",".join(COLUMNS), "-1.0,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,0"], "line 2"),
    ([",".join(COLUMNS), "-1.0,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,180"], "line 2"),
    ([",".join(COLUMNS), "-1.0,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,nan"], "line 2"),
])
def test_a_broken_timeline_asks_to_render_again(tmp_path, lines, problem):
    path = tmp_path / "match.pov.csv"
    path.write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(MetadataFailed, match=f"{problem}.*ready"):
        read_pov_timeline(path, VIDEO_SECONDS)


def test_a_timeline_that_is_not_utf_8_asks_to_render_again(tmp_path):
    path = tmp_path / "match.pov.csv"
    path.write_bytes(",".join(COLUMNS).encode() + b"\n-1.0,\xff\xfe\n")

    with pytest.raises(MetadataFailed, match="is not a UTF-8 CSV file.*ready"):
        read_pov_timeline(path, VIDEO_SECONDS)
