from dataclasses import replace
from pathlib import Path

import pytest

from autohighlights_common.highlights import FrameTimeStatus
from autohighlights_common.settings import RendererJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import ClipView

from errors import CaptureProblem
from goal_shot import CAR_FIELDS, LOG_COLUMNS
from obs import FrameStats
from segments import Clip, Segment
from top_clips import clip_seconds, clip_segment, clip_window, kickoff_time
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


def test_the_scorer_s_clip_shows_from_its_first_frame_to_just_before_the_replay_overlay():
    log = cars_log((30, PLAYING, True))

    assert clip_window(ClipView.PLAYER, clip(27, 30.5, still=0.6), log, 27 * FPS, TOP) == (-30.5, -3.5, -0.6)
    # The replay paused a bit late.
    assert clip_window(ClipView.PLAYER, clip(27, 30.5, still=0.4), log, 27 * FPS, TOP) == (-30.5, -3.5, -0.6)


def test_the_scorer_s_clip_starts_at_the_kickoff_however_short_it_is():
    log = cars_log((10, PLAYING, True), (4, WAITING, False), (1.8, WAITING, True), (20, PLAYING, True))

    assert clip_window(ClipView.PLAYER, clip(20, 23.5, still=0.6), log, 20 * FPS, TOP) == (-9.5, -3.5, -0.6)


def test_the_replay_starts_3_seconds_of_play_before_the_goal_and_leaves_out_the_run_up():
    # 2 s at normal speed and 1 at half speed, then 2.9 at half speed.
    assert clip_window(ClipView.REPLAY, clip(13, 19.3), None, 390, TOP) == (-10.3, -6.3, -0.5)


def test_a_replay_never_starts_before_its_first_frame():
    assert clip_window(ClipView.REPLAY, clip(1, 7.3), None, 30, TOP) == (-7.3, -6.3, -0.5)


@pytest.mark.parametrize("change", [
    {"goal": FrameTime(FrameTimeStatus.UNAVAILABLE, reason="skipped")}, {"still_seconds": 7.0},
])
def test_a_clip_without_its_goal_fails(change):
    with pytest.raises(CaptureProblem, match="goal"):
        clip_window(ClipView.REPLAY, replace(clip(13, 19.3), **change), None, 390, TOP)


def test_what_is_recorded_of_the_replay():
    assert clip_segment(ClipView.PLAYER, 100, 5, TOP) == Segment(73, 102.9)
    assert clip_segment(ClipView.REPLAY, 100, 5, TOP) == Segment(88, 102.9, 99)
    assert clip_segment(ClipView.PLAYER, 20, 5, TOP) == Segment(5, 22.9)


def test_how_long_a_clip_takes():
    assert clip_seconds(ClipView.PLAYER, TOP) == pytest.approx(29.9)
    assert clip_seconds(ClipView.REPLAY, TOP) == pytest.approx(11 + 3.9 * 2)
