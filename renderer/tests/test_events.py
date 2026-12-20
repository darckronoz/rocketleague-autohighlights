import pytest

from errors import CaptureProblem
from events import Capture, GoalEvent, ReplayGoal, ReplayGoals, capture_goals
from video_log import FrameTime, FrameTimeStatus

TOKEN = "3f2a9c"
STOPPED_AT = 1700000100.0
FRAMES_LOG = (f"attempt,{TOKEN}\nunix_seconds,frame\n"
              "1700000000.0000,0\n1700000040.0000,1200\n1700000080.0000,2400\n1700000101.0000,3000\n")
ZETA = ReplayGoal(1200, "Zeta", "blue")
ATOW = ReplayGoal(2400, "Atow.", "orange")


def status(goals: list[dict] | None, blue: int, orange: int) -> dict:
    return {"goals": goals, "team_scores": None if goals is None else {"blue": blue, "orange": orange}}


# --- ReplayGoals ---

def test_reads_the_goals_from_the_plugin_status_in_the_order_they_were_scored():
    goals = ReplayGoals.from_status(status([
        {"frame": 2400, "player_name": "Atow.", "team": "orange"},
        {"frame": 1200, "player_name": "Zeta", "team": "blue"},
    ], 1, 1))

    assert goals == ReplayGoals((ZETA, ATOW), {"blue": 1, "orange": 1})


def test_goals_the_plugin_could_not_read_are_none_never_an_empty_list():
    assert ReplayGoals.from_status(status(None, 0, 0)) is None


def test_a_match_without_goals_is_a_valid_empty_list():
    ReplayGoals((), {"blue": 0, "orange": 0}).check()


@pytest.mark.parametrize("goals, scores, message", [
    ((), {"blue": 2, "orange": 1}, r"lists 0 goals \(0 blue, 0 orange\), but the score is 2-1"),
    ((ZETA,), {"blue": 1, "orange": 1}, r"lists 1 goals \(1 blue, 0 orange\), but the score is 1-1"),
    ((ZETA, ATOW, ReplayGoal(2600, "Ghost", "none")), {"blue": 1, "orange": 1}, "lists 3 goals"),
])
def test_goals_that_dont_add_up_to_the_score_are_a_capture_problem(goals, scores, message):
    with pytest.raises(CaptureProblem, match=message):
        ReplayGoals(goals, scores).check()


# --- capture_goals ---

def test_times_each_goal_on_the_video():
    capture = capture_goals(ReplayGoals((ZETA, ATOW), {"blue": 1, "orange": 1}), FRAMES_LOG, TOKEN, STOPPED_AT)

    assert capture.complete
    assert capture.goals == (
        GoalEvent(1, ZETA, FrameTime(FrameTimeStatus.OK, -60.0)),
        GoalEvent(2, ATOW, FrameTime(FrameTimeStatus.OK, -20.0)),
    )
    assert capture.timing.ticks == 4


def test_zero_goals_is_a_complete_capture():
    capture = capture_goals(ReplayGoals((), {"blue": 0, "orange": 0}), FRAMES_LOG, TOKEN, STOPPED_AT)

    assert capture.complete
    assert capture.goals == ()


def test_a_goal_without_a_time_leaves_the_capture_complete():
    late = ReplayGoal(9000, "Zeta", "blue")

    capture = capture_goals(ReplayGoals((late,), {"blue": 1, "orange": 0}), FRAMES_LOG, TOKEN, STOPPED_AT)

    assert capture.complete
    assert capture.goals[0].time.status == FrameTimeStatus.OUTSIDE_SPAN


def test_a_stale_frames_log_is_a_capture_problem_never_zero_goals():
    capture = capture_goals(ReplayGoals((), {"blue": 0, "orange": 0}), FRAMES_LOG, "newer", STOPPED_AT)

    assert capture == Capture(problem=capture.problem)
    assert "another attempt" in capture.problem


def test_a_missing_frames_log_is_a_capture_problem():
    capture = capture_goals(ReplayGoals((ZETA,), {"blue": 1, "orange": 0}), None, TOKEN, STOPPED_AT)

    assert not capture.complete
    assert capture.goals == ()


def test_goals_the_plugin_could_not_read_are_a_capture_problem_with_the_timing_kept():
    capture = capture_goals(None, FRAMES_LOG, TOKEN, STOPPED_AT)

    assert capture.problem == "The AutoHighlights plugin could not read the replay's goals."
    assert capture.goals == ()
    assert capture.timing.ticks == 4


def test_goals_missing_from_the_list_are_a_capture_problem():
    capture = capture_goals(ReplayGoals((ZETA,), {"blue": 2, "orange": 0}), FRAMES_LOG, TOKEN, STOPPED_AT)

    assert not capture.complete
    assert capture.goals == ()
    assert "but the score is 2-0" in capture.problem
