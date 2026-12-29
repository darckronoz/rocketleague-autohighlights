from dataclasses import replace
from pathlib import Path

import pytest

from autohighlights_common.highlights import FrameTimeStatus
from autohighlights_common.settings import RendererJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import ClipView, TopClip

from errors import CaptureProblem
from goal_shot import CAR_FIELDS, LOG_COLUMNS
from obs import FrameStats
from segments import Clip, Segment
from top_clips import ClipPlan, clip_seconds, clip_window, kickoff_time, replay_plan, scorer_hit, scorer_plan
from video_log import FrameTick, FrameTime

TOP = example_settings(RendererJobSettings).top
STARTED_AT = 1700000000.0
# The replay frame of every second of the logs, at 30 a second.
FPS = 30
WAITING, PLAYING = (0, 0, 93), (900, -300, 400)


def cars_log(*parts: tuple[float, tuple | None, bool]) -> str:
    """A cars log with a sample every 0.1 s: for each part, how long it lasts, where the ball is, and whether the cars
    drive. It ends a second after the last one."""
    rows = [",".join(LOG_COLUMNS + [f"{key}:{field}" for key in ("a", "b") for field in CAR_FIELDS])]
    index = place = 0
    for seconds, ball, driving in (*parts, (1.0, PLAYING, False)):
        for _ in range(round(seconds * 10)):
            place += 60 if driving else 0
            car = [str(place), "2000", "17"] + ["0"] * (len(CAR_FIELDS) - 3)
            out = [""] * len(CAR_FIELDS)
            rows.append(",".join([f"{STARTED_AT + index / 10:.4f}", str(index * FPS // 10),
                                  *(map(str, ball) if ball else ["", "", ""]), *out, *car]))
            index += 1
    return "\n".join(rows) + "\n"


def kickoff(log: str, goal: float) -> float | None:
    """The kickoff before a goal `goal` seconds into the log, in seconds of the log."""
    found = kickoff_time(log, round(goal * FPS), STARTED_AT + goal)
    return None if found is None else round(found - STARTED_AT, 1)


def test_without_a_kickoff_there_is_none():
    assert kickoff(cars_log((10, PLAYING, True)), 9) is None


def test_the_kickoff_is_when_the_cars_start_to_move():
    assert kickoff(cars_log((4, WAITING, False), (1.8, WAITING, True), (10, PLAYING, True)), 12) == 4.0


def test_the_last_kickoff_before_the_goal_counts():
    # The end of the previous goal, without a ball, then its kickoff, the goal, and the next kickoff.
    log = cars_log((4, WAITING, False), (1.8, WAITING, True), (5, PLAYING, True), (3, None, True), (4, WAITING, False),
                   (1.8, WAITING, True), (3, PLAYING, True), (3, None, True), (4, WAITING, False), (2, WAITING, True))

    assert kickoff(log, 22) == 17.8


def test_a_segment_that_starts_past_the_countdown_shows_from_its_start():
    assert kickoff(cars_log((1.8, WAITING, True), (10, PLAYING, True)), 9) == 0.1


def test_a_ball_that_only_passes_over_the_centre_spot_is_no_kickoff():
    assert kickoff(cars_log((5, PLAYING, True), (0.3, WAITING, True), (5, PLAYING, True)), 9) is None
    assert kickoff(cars_log((5, PLAYING, True), (3, (0, 0, 900), True), (5, PLAYING, True)), 12) is None


@pytest.mark.parametrize("log", ["", "unix_seconds,frame\n1,2\n", cars_log((3, PLAYING, True)),
                                 cars_log((20, PLAYING, True)).replace("900,-300", "here,-300")])
def test_a_cars_log_that_cant_be_trusted_fails_the_clip(log):
    with pytest.raises(CaptureProblem, match="cars log"):
        kickoff_time(log, 100, STARTED_AT + 10)


def clip(goal: float, stopped: float, still: float = 0.5) -> Clip:
    """A clip whose first frame shows on the logs' start, with its goal and its end in seconds since then."""
    return Clip(Path("clip.mp4"), stopped + 0.3, FrameTime(FrameTimeStatus.OK, round(goal - stopped, 4)), still,
                (FrameTick(STARTED_AT, 0),), STARTED_AT + stopped, FrameStats(1, 0, 1, 0), (240.0,))


def test_what_is_recorded_of_the_scorer_s_view():
    assert scorer_plan(100, 5, TOP) == ClipPlan(Segment(85, 102.9), 100, 85)
    assert scorer_plan(12, 5, TOP) == ClipPlan(Segment(5, 14.9), 12, 5)


def scorer_clip(shown: float = 15.0, hit: float | None = None) -> TopClip:
    """The clip of a scorer's view with `shown` seconds before the goal, and their last hit `hit` seconds before it."""
    return TopClip("player.mp4", "player.boost.csv", -3.5 - shown, -3.5, -0.6, None if hit is None else -3.5 - hit)


@pytest.mark.parametrize("clip_shown, hit, shown_from, slow", [
    pytest.param(15, 3, 93, ((96.25, 97.75), (99.25, 100.75)), id="far from the goal"),
    pytest.param(15, 1, 95, ((98.25, 100.75),), id="close to the goal"),
    pytest.param(15, 1.5, 94.5, ((97.75, 100.75),), id="where the slow parts touch"),
    pytest.param(15, 0, 96, ((99.25, 100.75),), id="on the goal's frame"),
    pytest.param(15, None, 96, ((99.25, 100.75),), id="not found"),
    pytest.param(15, 9, 87, ((90.25, 91.75), (99.25, 100.75)), id="early, shown in full"),
    pytest.param(15, 13, 85, ((86.25, 87.75), (99.25, 100.75)), id="so early that the scorer's view starts later"),
    pytest.param(4.5, 4, 95.5, ((95.5, 96.75), (99.25, 100.75)), id="just after a kickoff"),
    pytest.param(3, None, 97, ((99.25, 100.75),), id="not found, after a kickoff"),
])
def test_the_replay_starts_before_the_hit_and_is_slow_around_it_and_around_the_goal(clip_shown, hit, shown_from, slow):
    plan = replay_plan(100, 5, scorer_clip(clip_shown, hit), TOP)

    assert plan == ClipPlan(Segment(shown_from - 12, 102.9, slow), 100, shown_from)


def test_a_replay_is_not_recorded_from_before_its_start():
    assert replay_plan(12, 5, scorer_clip(7, 3), TOP) == ClipPlan(
        Segment(5, 14.9, ((8.25, 9.75), (11.25, 12.75))), 12, 5)


def test_the_scorer_s_clip_shows_from_15_s_before_the_goal_to_just_before_the_replay_overlay():
    plan = scorer_plan(100, 5, TOP)

    assert clip_window(plan, clip(15, 18.5, still=0.6)) == (-18.5, -3.5, -0.6)
    # The replay paused a bit late.
    assert clip_window(plan, clip(15, 18.5, still=0.4)) == (-18.5, -3.5, -0.6)


def test_a_jump_that_landed_early_adds_nothing_to_the_scorer_s_clip():
    assert clip_window(scorer_plan(100, 5, TOP), clip(19, 22.5, still=0.6)) == (-18.5, -3.5, -0.6)


def test_the_scorer_s_clip_starts_at_the_kickoff_however_short_it_is():
    assert clip_window(scorer_plan(100, 5, TOP), clip(15, 18.5, still=0.6), STARTED_AT + 9) == (-9.5, -3.5, -0.6)


@pytest.mark.parametrize("hit, before, goal", [
    # After the goal: 0.75 s at half speed, then 2.15.
    pytest.param(3, 9.25, 21.25, id="two slow parts"),
    pytest.param(1, 6.75, 18.75, id="one slow part"),
    pytest.param(None, 4.75, 16.75, id="no hit, or a clip saved before the hits were"),
])
def test_what_a_replay_shows_leaves_out_the_run_up(hit, before, goal):
    window = clip_window(replay_plan(100, 5, scorer_clip(hit=hit), TOP), clip(goal, goal + 4.15))

    assert window == (pytest.approx(-4.15 - before), -4.15, -0.5)


def test_a_replay_never_shows_from_before_its_first_frame():
    assert clip_window(replay_plan(100, 5, scorer_clip(hit=3), TOP), clip(2, 6.15)) == (-6.15, -4.15, -0.5)


@pytest.mark.parametrize("change", [
    {"goal": FrameTime(FrameTimeStatus.UNAVAILABLE, reason="skipped")}, {"still_seconds": 7.0},
])
def test_a_clip_without_its_goal_fails(change):
    with pytest.raises(CaptureProblem, match="goal"):
        clip_window(replay_plan(100, 5, scorer_clip(), TOP), replace(clip(16.75, 20.9), **change))


def touches_log(*frames: int, length: int = 100) -> str:
    """A cars log with a sample every 0.1 s and a replay frame each, where the player "a" touches the ball on each of
    `frames`."""
    rows = [",".join(LOG_COLUMNS + [f"a:{field}" for field in CAR_FIELDS])]
    for index in range(length):
        touches = sum(frame <= index for frame in frames)
        rows.append(f"{STARTED_AT + index / 10:.4f},{index},0,0,93,100,0,17,0,4,4,0,{touches},{touches}")
    return "\n".join(rows) + "\n"


@pytest.mark.parametrize("touches, hit", [((20, 40), -5.0), ((40, 75), -5.0), ((20,), None), ((), None)])
def test_the_hit_is_the_scorer_s_last_touch_since_the_previous_goal(touches, hit):
    assert scorer_hit(touches_log(*touches), "a", clip(7, 9), goal_frame=70, previous_goal_frame=30) == hit


def test_a_hit_logged_a_moment_after_the_goal_is_on_the_goal():
    assert scorer_hit(touches_log(70), "a", clip(6.95, 9), goal_frame=70, previous_goal_frame=-1) == -2.05


def test_a_cars_log_that_ends_early_fails_the_clip():
    with pytest.raises(CaptureProblem, match="ends before the recording"):
        scorer_hit(touches_log(40, length=80), "a", clip(7, 9), goal_frame=70, previous_goal_frame=-1)


def test_how_long_a_clip_takes_at_most():
    assert clip_seconds(ClipView.PLAYER, TOP) == pytest.approx(17.9)
    assert clip_seconds(ClipView.REPLAY, TOP) == pytest.approx(32.9)
