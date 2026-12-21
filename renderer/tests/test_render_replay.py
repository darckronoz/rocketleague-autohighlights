from types import SimpleNamespace
from uuid import UUID

from autohighlights_common.highlights import GoalCapture
from autohighlights_common.matches import Match

from events import ReplayGoals
from render_replay import goal_events
from test_events import ATTEMPT, FRAMES_LOG, PLAYERS, ZETA, ZETA_GOAL

MATCH = Match(7, 3, UUID(ATTEMPT.ballchasing_id), "https://example/replay", None)
REPLAY = SimpleNamespace(goals=ReplayGoals((ZETA_GOAL,), {"blue": 1, "orange": 0}), players=PLAYERS)


def test_goal_events_give_the_capture_its_events_file_and_what_the_db_saves():
    capture, events, goals = goal_events(MATCH, REPLAY, ZETA, ATTEMPT, SimpleNamespace(frames_log=lambda: FRAMES_LOG))

    assert capture.complete
    assert '"token": "3f2a9c"' in events
    assert (goals.token, goals.problem, [event.frame for event in goals.events]) == (ATTEMPT.token, None, [1200])


def test_goal_events_never_fail_the_render(capsys):
    def broken() -> str:
        raise OSError("disk gone")

    capture, events, goals = goal_events(MATCH, REPLAY, ZETA, ATTEMPT, SimpleNamespace(frames_log=broken))

    problem = "Capturing the goals failed unexpectedly: OSError('disk gone')"
    assert capture.problem == problem
    assert '"complete": false' in events
    assert goals == GoalCapture(ATTEMPT.token, 1, (), problem)
    assert "OSError: disk gone" in capsys.readouterr().err
