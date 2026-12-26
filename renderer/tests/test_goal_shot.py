import pytest

from autohighlights_common.highlights import FrameTimeStatus, GoalScore, ReplayPlayer, ScorerMatch, ShotSurface

from errors import CaptureProblem
from events import GoalEvent, ReplayGoal, Scorer
from goal_shot import CAR_FIELDS, LOG_COLUMNS, GoalShot, goal_points, goal_shot, read_cars_log, score_goals
from video_log import FrameTime

KEY = "Steam|1|0"
RIVAL = "Epic|abc|0"
GOAL_FRAME = 100
LOG_STARTED_AT = 1700000000
ZETA = ReplayPlayer(KEY, "Zeta", "blue", "steam", "1", "")
GROUND = {"z": 17, "wheels": 4, "world_wheels": 4}
WALL = {"z": 700, "on_wall": 1, "wheels": 4, "world_wheels": 4}
AIR = {"z": 900}
# The wheels on the ball: the game says the car is on a wall.
RESET = {"z": 900, "on_wall": 1, "wheels": 4}


def log(*states: dict, key: str = KEY) -> str:
    """A cars log with a game frame every 0.1 s and a replay frame each, from replay frame 0. The ball is 100 units over
    the car. Each state's keys are fields of the car, or `far`, with the ball away. A state of None is a car out of
    play."""
    header = LOG_COLUMNS + [f"{player}:{field}" for player in (RIVAL, key) for field in CAR_FIELDS]
    rows = [",".join(header)]
    for index, state in enumerate(states):
        rival = ["0"] * len(CAR_FIELDS)
        if state is None:
            car, ball = [""] * len(CAR_FIELDS), ["", "", ""]
        else:
            car = [str(state.get(field, 0)) for field in CAR_FIELDS]
            ball = ["0", "0", str(state["z"] + (1000 if state.get("far") else 100))]
        rows.append(",".join([f"{LOG_STARTED_AT + index / 10:.4f}", str(index), *ball, *rival, *car]))
    return "\n".join(rows) + "\n"


def shot(*states: dict, goal_frame: int = GOAL_FRAME) -> GoalShot:
    return goal_shot(read_cars_log(log(*states), KEY, LOG_STARTED_AT), goal_frame)


def touched(state: dict, touches: int = 1) -> dict:
    return state | {"last_touch_frame": touches}


@pytest.mark.parametrize(("state", "surface", "height"), [
    (GROUND, ShotSurface.GROUND, 17), (WALL, ShotSurface.WALL, 700), (AIR, ShotSurface.AIR, 900),
])
def test_tells_what_the_scorer_was_on_at_their_last_touch(state, surface, height):
    assert shot(state, touched(state), touched(GROUND)) == GoalShot(1, surface, height, 0)


def test_the_last_touch_before_the_goal_counts():
    states = (GROUND, touched(GROUND), touched(AIR), touched(AIR, 2), touched(AIR, 3))

    assert shot(*states, goal_frame=3) == GoalShot(3, ShotSurface.AIR, 900, 0)


@pytest.mark.parametrize("counter", ["last_touch_frame", "touches"])
def test_a_touch_only_one_counter_has_counts(counter):
    states = (GROUND, touched(GROUND), touched(AIR), touched(AIR) | {counter: 2})

    assert shot(*states) == GoalShot(3, ShotSurface.AIR, 900, 0)


def test_counts_a_reset_the_scorer_touched_the_ball_after():
    assert shot(GROUND, AIR, RESET, touched(RESET), touched(AIR), touched(AIR), touched(AIR, 2)).resets == 1


def test_counts_each_reset_of_the_same_flight():
    flight = [AIR, RESET, AIR, AIR, AIR, RESET, AIR, AIR, AIR, RESET, AIR, AIR, AIR]

    assert shot(GROUND, *flight, touched(AIR)).resets == 3


def test_wheels_that_lose_the_ball_for_a_moment_are_one_reset():
    assert shot(GROUND, RESET, AIR, RESET, AIR, AIR, touched(AIR)).resets == 1


def test_a_reset_from_the_last_touch_itself_doesnt_count():
    assert shot(GROUND, AIR, AIR, RESET, touched(RESET), touched(AIR)).resets == 0


def test_a_reset_flipped_into_the_ball_at_once_counts():
    assert shot(GROUND, AIR, RESET, touched(RESET), touched(AIR, 2) | {"dodging": 1}).resets == 1


def test_a_reset_before_landing_doesnt_count():
    assert shot(GROUND, RESET, AIR, AIR, GROUND, AIR, AIR, touched(AIR)).resets == 0


@pytest.mark.parametrize("state", [RESET | {"far": True}, RESET | {"wheels": 2}])
def test_wheels_on_another_car_or_too_few_give_no_reset(state):
    assert shot(GROUND, AIR, state, AIR, AIR, AIR, touched(AIR)).resets == 0


def test_skips_the_frames_with_the_car_out_of_play():
    assert shot(GROUND, None, AIR, touched(AIR)) == GoalShot(3, ShotSurface.AIR, 900, 0)


@pytest.mark.parametrize("states", [(None,), (AIR,), (touched(AIR), touched(AIR))])
def test_a_goal_without_a_touch_in_the_log_is_a_capture_problem(states):
    with pytest.raises(CaptureProblem, match="no touch by the scorer before the goal at frame 100"):
        shot(*states)


def test_a_scorer_who_isnt_in_the_log_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="has no Steam"):
        read_cars_log(log(GROUND, key="Steam|2|0"), KEY, LOG_STARTED_AT)


@pytest.mark.parametrize("row", ["1700000000.2,1,0", log(GROUND, {"z": float("nan")}).splitlines()[2]])
def test_a_malformed_or_cut_sample_is_a_capture_problem(row):
    with pytest.raises(CaptureProblem, match="line 3 is not a sample"):
        read_cars_log(log(GROUND) + row, KEY, LOG_STARTED_AT)


@pytest.mark.parametrize("states", [(), (GROUND, None, GROUND)])
def test_a_log_that_ends_before_the_recording_is_a_capture_problem(states):
    """As one cut off, or left from an earlier render."""
    with pytest.raises(CaptureProblem, match="ends before the recording did"):
        read_cars_log(log(*states), KEY, LOG_STARTED_AT + 0.3)


def test_a_log_may_end_with_the_car_out_of_play():
    assert len(read_cars_log(log(GROUND, None), KEY, LOG_STARTED_AT + 0.1)) == 1


@pytest.mark.parametrize(("surface", "height", "resets", "points"), [
    (ShotSurface.GROUND, 17, 0, 1),
    (ShotSurface.WALL, 100, 0, 1),
    (ShotSurface.WALL, 900, 0, 1),
    (ShotSurface.AIR, 299.9, 0, 1),
    (ShotSurface.AIR, 300, 0, 2),
    (ShotSurface.AIR, 900, 0, 2),
    (ShotSurface.AIR, 900, 1, 3),
    (ShotSurface.AIR, 900, 3, 5),
    (ShotSurface.AIR, 150, 1, 3),
])
def test_a_goal_s_points(surface, height, resets, points):
    assert goal_points(GoalShot(1, surface, height, resets), 300) == points


def goals(*frames: int, scorer: Scorer = Scorer(ScorerMatch.RESOLVED, ZETA)) -> list[GoalEvent]:
    return [GoalEvent(order, ReplayGoal(frame, "Zeta", "blue"), scorer, True, FrameTime(FrameTimeStatus.OK, -1.0))
            for order, frame in enumerate(frames, start=1)]


def score(events: list[GoalEvent], *states: dict) -> dict:
    """The scores, with the problems as text."""
    scores = score_goals(events, log(*states), LOG_STARTED_AT, 300)
    return {order: str(each) if isinstance(each, CaptureProblem) else each for order, each in scores.items()}


def test_scores_every_goal_overtime_included():
    """Overtime only adds more replay frames after the last goal of the regular time."""
    states = [GROUND, touched(GROUND), touched(GROUND), None, touched(GROUND), touched(AIR), touched(AIR, 2)]

    assert score(goals(2, 6), *states) == {1: GoalScore(ShotSurface.GROUND, 17, 0, 1),
                                           2: GoalScore(ShotSurface.AIR, 900, 0, 2)}


def test_a_touch_before_the_previous_goal_never_scores_the_next_one():
    states = [GROUND, touched(AIR), touched(AIR), touched(GROUND), touched(GROUND), touched(GROUND)]

    assert score(goals(2, 5), *states) == {
        1: GoalScore(ShotSurface.AIR, 900, 0, 2),
        2: "The cars log has no touch by the scorer before the goal at frame 5.",
    }


@pytest.mark.parametrize("match", [ScorerMatch.AMBIGUOUS, ScorerMatch.NOT_FOUND, ScorerMatch.UNCERTAIN_TEAM])
def test_a_goal_of_an_unknown_scorer_has_no_score_but_the_others_do(match):
    events = goals(1, 3)
    events[0] = goals(1, scorer=Scorer(match))[0]

    assert score(events, GROUND, touched(GROUND), touched(GROUND), touched(GROUND, 2)) == {
        1: f"The scorer isn't known: {match}.", 2: GoalScore(ShotSurface.GROUND, 17, 0, 1)}
