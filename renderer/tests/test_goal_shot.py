import pytest

from errors import CaptureProblem
from goal_shot import CAR_FIELDS, LOG_COLUMNS, GoalShot, Surface, goal_shot, read_cars_log

KEY = "Steam|1|0"
RIVAL = "Epic|abc|0"
GOAL_FRAME = 100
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
        rows.append(",".join([f"{1700000000 + index / 10:.4f}", str(index), *ball, *rival, *car]))
    return "\n".join(rows) + "\n"


def shot(*states: dict, goal_frame: int = GOAL_FRAME) -> GoalShot:
    return goal_shot(read_cars_log(log(*states), KEY), goal_frame)


def touched(state: dict, touches: int = 1) -> dict:
    return state | {"last_touch_frame": touches}


@pytest.mark.parametrize(("state", "surface", "height"), [
    (GROUND, Surface.GROUND, 17), (WALL, Surface.WALL, 700), (AIR, Surface.AIR, 900),
])
def test_tells_what_the_scorer_was_on_at_their_last_touch(state, surface, height):
    assert shot(state, touched(state), touched(GROUND)) == GoalShot(1, surface, height, 0)


def test_the_last_touch_before_the_goal_counts():
    states = (GROUND, touched(GROUND), touched(AIR), touched(AIR, 2), touched(AIR, 3))

    assert shot(*states, goal_frame=3) == GoalShot(3, Surface.AIR, 900, 0)


@pytest.mark.parametrize("counter", ["last_touch_frame", "touches"])
def test_a_touch_only_one_counter_has_counts(counter):
    assert shot(GROUND, touched(GROUND), touched(AIR), touched(AIR) | {counter: 2}) == GoalShot(3, Surface.AIR, 900, 0)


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
    assert shot(GROUND, None, AIR, touched(AIR)) == GoalShot(3, Surface.AIR, 900, 0)


@pytest.mark.parametrize("states", [(), (AIR,), (touched(AIR), touched(AIR))])
def test_a_goal_without_a_touch_in_the_log_is_a_capture_problem(states):
    with pytest.raises(CaptureProblem, match="no touch by the scorer before the goal at frame 100"):
        shot(*states)


def test_a_scorer_who_isnt_in_the_log_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="has no Steam"):
        read_cars_log(log(GROUND, key="Steam|2|0"), KEY)


def test_a_malformed_or_cut_sample_is_a_capture_problem():
    with pytest.raises(CaptureProblem, match="line 3 is not a sample"):
        read_cars_log(log(GROUND) + "1700000000.2,1,0", KEY)
