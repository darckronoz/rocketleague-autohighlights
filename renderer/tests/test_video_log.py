import pytest

from autohighlights_common.highlights import FrameTimeStatus

from errors import CaptureProblem
from video_log import (
    FrameTick,
    FrameTime,
    TimingDiagnostics,
    frame_time,
    read_frame_log,
    timing_diagnostics,
)

TOKEN = "3f2a9c"
STOPPED_AT = 1700000100.0


def frames_log(*samples: tuple[float, int], token: str = TOKEN) -> str:
    rows = "".join(f"{seconds:.4f},{frame}\n" for seconds, frame in samples)
    return f"attempt,{token}\nunix_seconds,frame\n{rows}"


def ticks(*samples: tuple[float, int]) -> tuple[FrameTick, ...]:
    return tuple(FrameTick(seconds, frame) for seconds, frame in samples)


def at(seconds_to_end: float) -> FrameTime:
    return FrameTime(FrameTimeStatus.OK, seconds_to_end)


# --- read_frame_log ---

def test_reads_the_ticks_of_its_attempt():
    log = frames_log((1700000000.0, 0), (1700000000.0042, 0), (1700000101.0, 9000))

    assert read_frame_log(log, TOKEN, STOPPED_AT) == ticks(
        (1700000000.0, 0), (1700000000.0042, 0), (1700000101.0, 9000))


def test_a_missing_log_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="no frames log"):
        read_frame_log(None, TOKEN, STOPPED_AT)


@pytest.mark.parametrize("log", [
    frames_log((1700000101.0, 0), token="older"),
    "unix_seconds,frame\n1700000101.0000,0\n",
    "",
])
def test_a_log_of_another_attempt_is_never_taken(log):
    with pytest.raises(CaptureProblem, match="another attempt"):
        read_frame_log(log, TOKEN, STOPPED_AT)


def test_a_log_without_its_header_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="header"):
        read_frame_log(f"attempt,{TOKEN}\nunix_seconds,replay_frame\n1700000101.0,0\n", TOKEN, STOPPED_AT)


@pytest.mark.parametrize("row", ["1700000101.0,", "1700000101.0,ten", "1700000101.0,3,4", "nan,3", "1700000101.0,-1"])
def test_a_malformed_sample_is_a_capture_problem(row):
    with pytest.raises(CaptureProblem, match="line 4 is not a sample"):
        read_frame_log(f"{frames_log((1700000000.0, 0))}{row}\n", TOKEN, STOPPED_AT)


def test_a_clock_going_back_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="clock went back at frames log line 4"):
        read_frame_log(frames_log((1700000050.0, 10), (1700000049.0, 11), (1700000101.0, 12)), TOKEN, STOPPED_AT)


def test_a_log_without_samples_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="no samples"):
        read_frame_log(frames_log(), TOKEN, STOPPED_AT)


def test_a_log_cut_off_before_the_recording_stopped_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="ends 2.50 s before the recording did"):
        read_frame_log(frames_log((1700000000.0, 0), (1700000097.5, 8900)), TOKEN, STOPPED_AT)


# --- frame_time ---

def test_times_a_frame_from_the_game_frame_that_first_shows_it():
    log = ticks((1700000000.0, 0), (1700000040.0, 1199), (1700000040.004, 1200), (1700000040.008, 1200),
                (1700000101.0, 1201))

    assert frame_time(log, 1200, STOPPED_AT) == at(-59.996)


@pytest.mark.parametrize("log_started_after_video", [0.3, 1.8])
@pytest.mark.parametrize("video_seconds", [480.0, 900.0])
def test_counts_back_from_the_stop_whatever_the_log_start_and_the_render_length(log_started_after_video, video_seconds):
    """OBS starts before the replay is released, by a delay that varies, so the log never says where the video starts.
    The editor adds the probed length of the render to the time counted back from its end."""
    video_started = STOPPED_AT - video_seconds
    goal_at = video_started + 120.0
    log = ticks((video_started + log_started_after_video, 0), (goal_at - 0.004, 3599), (goal_at, 3600),
                (STOPPED_AT + 2, 9000))

    shown = frame_time(log, 3600, STOPPED_AT)

    assert shown.status == FrameTimeStatus.OK
    assert shown.seconds_to_end < 0
    assert video_seconds + shown.seconds_to_end == pytest.approx(120.0, abs=1e-4)


def test_times_a_frame_skipped_over_between_the_two_game_frames_around_it():
    log = ticks((1700000000.0, 0), (1700000050.0, 1499), (1700000050.03, 1502), (1700000101.0, 1600))

    assert frame_time(log, 1500, STOPPED_AT) == at(-49.99)


@pytest.mark.parametrize("before, after, reason", [
    ((1700000050.0, 1499), (1700000050.2, 1505), "from frame 1499 to 1505 in 200 ms"),
    ((1700000050.0, 1499), (1700000050.01, 1800), "from frame 1499 to 1800 in 10 ms"),
])
def test_a_frame_jumped_over_is_unavailable_never_guessed(before, after, reason):
    log = ticks((1700000000.0, 0), before, after, (1700000101.0, 1900))

    shown = frame_time(log, 1500, STOPPED_AT)

    assert shown.status == FrameTimeStatus.UNAVAILABLE
    assert shown.seconds_to_end is None
    assert reason in shown.reason


def test_a_pause_before_the_frame_doesnt_move_it():
    log = ticks((1700000000.0, 0), (1700000050.0, 1499), (1700000055.0, 1499), (1700000055.004, 1500),
                (1700000101.0, 1600))

    assert frame_time(log, 1500, STOPPED_AT) == at(-44.996)


def test_only_the_first_time_a_frame_shows_counts_when_the_replay_jumps_back():
    """As when a goal replay plays again: the goal counts once, where it was scored."""
    log = ticks((1700000000.0, 0), (1700000050.0, 1500), (1700000051.0, 1530), (1700000051.004, 1400),
                (1700000054.0, 1500), (1700000101.0, 1600))

    assert frame_time(log, 1500, STOPPED_AT) == at(-50.0)


def test_times_a_frame_near_the_start():
    log = ticks((1700000000.0, 5), (1700000000.004, 6), (1700000101.0, 9000))

    assert frame_time(log, 6, STOPPED_AT) == at(-99.996)


def test_times_a_frame_just_before_the_stop():
    log = ticks((1700000000.0, 0), (1700000099.996, 8999), (1700000100.0, 9000), (1700000101.0, 9001))

    assert frame_time(log, 9000, STOPPED_AT) == at(0.0)


def test_times_an_overtime_goal_late_in_a_long_replay():
    log = ticks((1700000000.0, 0), (1700000095.0, 14399), (1700000095.004, 14400), (1700000101.0, 14500))

    assert frame_time(log, 14400, STOPPED_AT) == at(-4.996)


@pytest.mark.parametrize("frame, reason", [
    (9500, "got to frame 9100, never to 9500"),
    (3, "already at frame 5 when the log started"),
    (9100, "showed 0.50 s after the recording stopped"),
])
def test_a_frame_outside_the_recording_is_flagged_not_moved_to_its_edge(frame, reason):
    log = ticks((1700000000.0, 5), (1700000099.0, 9000), (1700000100.5, 9100))

    shown = frame_time(log, frame, STOPPED_AT)

    assert shown == FrameTime(FrameTimeStatus.OUTSIDE_SPAN, None, shown.reason)
    assert reason in shown.reason


def test_a_frame_already_shown_when_the_log_started_is_unavailable():
    log = ticks((1700000000.0, 5), (1700000101.0, 9000))

    shown = frame_time(log, 5, STOPPED_AT)

    assert shown.status == FrameTimeStatus.UNAVAILABLE
    assert "already showed frame 5" in shown.reason


# --- timing_diagnostics ---

def test_diagnoses_how_the_replay_played_while_recorded():
    log = ticks((1700000000.0, 0), (1700000000.5, 2), (1700000003.0, 2), (1700000003.004, 1),
                (1700000099.0, 9000), (1700000102.0, 9000), (1700000110.0, 9000))

    assert timing_diagnostics(log, STOPPED_AT) == TimingDiagnostics(
        ticks=7,
        first_frame=0,
        last_recorded_frame=9000,
        largest_tick_gap_seconds=95.996,
        frame_skips=2,
        backward_jumps=1,
        longest_still_seconds=2.5,
        log_started_before_stop_seconds=100.0,
        log_ended_after_stop_seconds=10.0,
    )
