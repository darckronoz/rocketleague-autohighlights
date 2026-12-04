"""The POV timeline and the thumbnail's moment, with made-up flights at the ball.

The camera looks along +X with a 90 degree field of view, 60 units above the car, as a player's camera follows them.
"""

import math

import pytest

from errors import MetadataFailed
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

ASPECT = 16 / 9
VIDEO_SECONDS = 60.0
AIR_HEIGHT = 440
GROUND_HEIGHT = 17
UNREAL_ROTATIONS_PER_RADIAN = 65536 / (2 * math.pi)
# From the car: in front of it, a little above, and in the thumbnail.
IN_FRONT = Vector(400, 0, 60)
LOOKING_AHEAD = Camera(Vector(0, 0, 0), Rotation(0, 0, 0), 90)


def facing(direction: Vector) -> Rotation:
    pitch = math.atan2(direction.z, math.hypot(direction.x, direction.y))
    yaw = math.atan2(direction.y, direction.x)
    return Rotation(pitch * UNREAL_ROTATIONS_PER_RADIAN, yaw * UNREAL_ROTATIONS_PER_RADIAN, 0)


def flight(start: float, *, height: float = AIR_HEIGHT, on_ground: bool = False, ball_from_car: Vector = IN_FRONT,
           rotation: Rotation | None = None, reach: float = 0.6) -> list[Sample]:
    """The car flying at the ball, 0.1 s apart: 404 units away, then 303, then `reach` of the way there (a hit)."""
    start_at = Vector(300, 0, height)
    ball = Vector(start_at.x + ball_from_car.x, start_at.y + ball_from_car.y, start_at.z + ball_from_car.z)
    camera = Camera(Vector(0, 0, height + 60), Rotation(0, 0, 0), 90)
    samples = []
    for index, fraction in enumerate((0, 0.25, reach)):
        location = Vector(start_at.x + ball_from_car.x * fraction, start_at.y + ball_from_car.y * fraction,
                          start_at.z + ball_from_car.z * fraction)
        car = Car(location, rotation or facing(ball_from_car), on_ground, False)
        samples.append(Sample(start + index * 0.1, car, ball, camera))
    return samples


def test_projects_a_point_straight_ahead_to_the_centre():
    assert LOOKING_AHEAD.project(Vector(500, 0, 0), ASPECT) == pytest.approx((0.5, 0.5))


def test_projects_points_to_the_right_and_above():
    right_x, _ = LOOKING_AHEAD.project(Vector(500, 250, 0), ASPECT)
    _, above_y = LOOKING_AHEAD.project(Vector(500, 0, 100), ASPECT)

    # 90 degrees across: half the depth to the right is a quarter of the width.
    assert right_x == pytest.approx(0.75)
    assert above_y == pytest.approx(0.5 - 0.5 * 100 * ASPECT / 500)


def test_projects_nothing_behind_the_camera():
    assert LOOKING_AHEAD.project(Vector(-500, 0, 0), ASPECT) is None


def test_follows_the_camera_s_yaw_and_pitch():
    left_and_down = Camera(Vector(0, 0, 0), Rotation(-8192, 16384, 0), 90)

    assert left_and_down.project(Vector(0, 500, -500), ASPECT) == pytest.approx((0.5, 0.5))


def test_picks_the_flight_just_before_the_hit():
    moment = pick_moment(flight(10), VIDEO_SECONDS, ASPECT)

    # The later of the two moments before the hit: the car has climbed towards the ball.
    assert moment == Moment(pytest.approx(10.1), True)


def test_prefers_an_aerial_hit_to_a_ground_hit():
    samples = flight(5, height=GROUND_HEIGHT, on_ground=True) + flight(20)

    assert pick_moment(samples, VIDEO_SECONDS, ASPECT).seconds == pytest.approx(20.1)


def test_prefers_the_highest_aerial():
    samples = flight(5) + flight(20, height=900) + flight(40)

    assert pick_moment(samples, VIDEO_SECONDS, ASPECT).seconds == pytest.approx(20.1)


def test_falls_back_to_a_ground_hit():
    moment = pick_moment(flight(5, height=GROUND_HEIGHT, on_ground=True), VIDEO_SECONDS, ASPECT)

    assert moment == Moment(pytest.approx(5.1), False)


def test_a_low_jump_is_not_an_aerial():
    moment = pick_moment(flight(5, height=200), VIDEO_SECONDS, ASPECT)

    assert not moment.aerial


def test_needs_a_hit():
    with pytest.raises(MetadataFailed):
        pick_moment(flight(5, reach=0.38), VIDEO_SECONDS, ASPECT)


def test_needs_the_ball_in_front_of_the_car():
    with pytest.raises(MetadataFailed):
        pick_moment(flight(5, rotation=Rotation(0, 32768, 0)), VIDEO_SECONDS, ASPECT)


def test_needs_the_ball_in_the_thumbnail():
    with pytest.raises(MetadataFailed):
        pick_moment(flight(5, ball_from_car=Vector(400, 600, 60)), VIDEO_SECONDS, ASPECT)


def test_needs_the_ball_clear_of_the_car():
    with pytest.raises(MetadataFailed):
        pick_moment(flight(5, ball_from_car=Vector(400, 0, -20)), VIDEO_SECONDS, ASPECT)


def test_needs_the_moment_in_the_video():
    with pytest.raises(MetadataFailed):
        pick_moment(flight(-1) + flight(VIDEO_SECONDS), VIDEO_SECONDS, ASPECT)


def test_skips_moments_without_the_car_the_ball_or_the_camera():
    first, second, hit = flight(5)
    samples = [Sample(first.seconds, None, first.ball, first.camera), Sample(second.seconds, second.car, None, None), hit]

    with pytest.raises(MetadataFailed):
        pick_moment(samples, VIDEO_SECONDS, ASPECT)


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
    with pytest.raises(MetadataFailed, match="rendered before the renderer saved the POV log.*downloaded"):
        read_pov_timeline(tmp_path / "match.pov.csv", VIDEO_SECONDS)


@pytest.mark.parametrize(("lines", "problem"), [
    ([], "no POV samples"),
    (["seconds_to_end,car_x", "-1.0,2"], "columns"),
    ([",".join(COLUMNS), "-1.0,1,2,,4,5,6,1,0,7,8,9,10,11,12,13,14,15,110"], "line 2"),
    ([",".join(COLUMNS), "-1.0,1,2"], "line 2"),
    ([",".join(COLUMNS), "soon,1,2,3,4,5,6,1,0,7,8,9,10,11,12,13,14,15,110"], "line 2"),
])
def test_a_broken_timeline_asks_to_render_again(tmp_path, lines, problem):
    path = tmp_path / "match.pov.csv"
    path.write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(MetadataFailed, match=f"{problem}.*downloaded"):
        read_pov_timeline(path, VIDEO_SECONDS)
