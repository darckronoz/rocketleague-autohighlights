from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest

from autohighlights_common.highlights import GoalCapture, GoalScore, ShotSurface
from autohighlights_common.matches import Match

from errors import SetupError
from events import ReplayGoals
from goal_shot import CAR_FIELDS, LOG_COLUMNS
from render_replay import goal_events
from test_events import ATTEMPT, FRAMES_LOG, PLAYERS, STOPPED_AT, ZETA, ZETA_GOAL

MATCH = Match(7, 3, UUID(ATTEMPT.ballchasing_id), "https://example/replay", None)
REPLAY = SimpleNamespace(goals=ReplayGoals((ZETA_GOAL,), {"blue": 1, "orange": 0}), players=PLAYERS)
CARS_LOG = "\n".join([
    ",".join(LOG_COLUMNS + [f"{ZETA.key}:{field}" for field in CAR_FIELDS]),
    f"{STOPPED_AT - 61},1190,0,0,600,0,0,500,0,0,0,0,0,0",
    f"{STOPPED_AT - 60.5},1195,0,0,600,0,0,500,0,0,0,0,1,1",
    f"{STOPPED_AT + 1},3000,0,0,600,0,0,17,0,4,4,0,1,1",
])


def raises(error: Exception):
    def log() -> str:
        raise error

    return log


def captured(frames_log=lambda: FRAMES_LOG, cars_log=lambda: CARS_LOG):
    return goal_events(MATCH, REPLAY, ZETA, ATTEMPT, SimpleNamespace(frames_log=frames_log, cars_log=cars_log), 300)


def test_goal_events_give_the_capture_its_events_file_and_what_the_db_saves():
    capture, events, goals = captured()

    assert capture.complete
    assert '"token": "3f2a9c"' in events
    assert (goals.token, goals.problem, [event.frame for event in goals.events]) == (ATTEMPT.token, None, [1200])
    assert (goals.events[0].score, goals.events[0].score_problem) == (GoalScore(ShotSurface.AIR, 500, 0, 2), None)


@pytest.mark.parametrize(("cars_log", "problem"), [
    (raises(SetupError("The plugin wrote no cars log.")), "The plugin wrote no cars log."),
    (raises(OSError("disk gone")), "Scoring the goals failed unexpectedly: OSError('disk gone')"),
    (lambda: "\n".join(CARS_LOG.splitlines()[:-1]), "The cars log ends before the recording did."),
])
def test_a_cars_log_that_cant_be_trusted_only_leaves_the_goals_without_points(cars_log, problem):
    scored_capture, scored_events, scored = captured()

    capture, events, goals = captured(cars_log=cars_log)

    assert (capture, events) == (scored_capture, scored_events)
    assert goals == replace(scored, events=(replace(scored.events[0], score=None, score_problem=problem),))


def test_goal_events_never_fail_the_render(capsys):
    capture, events, goals = captured(frames_log=raises(OSError("disk gone")))

    problem = "Capturing the goals failed unexpectedly: OSError('disk gone')"
    assert capture.problem == problem
    assert '"complete": false' in events
    assert goals == GoalCapture(ATTEMPT.token, 1, (), problem)
    assert "OSError: disk gone" in capsys.readouterr().err
