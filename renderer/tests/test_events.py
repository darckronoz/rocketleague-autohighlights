import json
import unicodedata

import pytest

from autohighlights_common.highlights import FrameTimeStatus, GoalCapture, ReplayEvent, ReplayPlayer, ScorerMatch

from errors import CaptureProblem
from events import (
    Attempt,
    Capture,
    GoalEvent,
    ReplayGoal,
    ReplayGoals,
    Scorer,
    capture_goals,
    events_document,
    goal_capture,
    match_scorer,
)
from video_log import FrameTime

TOKEN = "3f2a9c"
STOPPED_AT = 1700000100.0
FRAMES_LOG = (f"attempt,{TOKEN}\nunix_seconds,frame\n"
              "1700000000.0000,0\n1700000040.0000,1200\n1700000080.0000,2400\n1700000101.0000,3000\n")
ZETA = ReplayPlayer("Steam|1|0", "Zeta", "blue", "steam", "1", "")
SEIKOO = ReplayPlayer("Epic|2|0", "Seikoo", "blue", "epic", "", "e2")
ATOW = ReplayPlayer("Steam|3|0", "Atow.", "orange", "steam", "3", "")
PLAYERS = (ZETA, SEIKOO, ATOW)
ZETA_GOAL = ReplayGoal(1200, "Zeta", "blue")
ATOW_GOAL = ReplayGoal(2400, "Atow.", "orange")
ATTEMPT = Attempt(7, "1b0c8a52-7d3e-4f6a-9b2c-5e8d1f4a3c6b", "1b0c8a52-7d3e-4f6a-9b2c-5e8d1f4a3c6b.replay", "1.4.0",
                  TOKEN, 30.0, 3000, STOPPED_AT, 100.0)


def status(goals: list[dict] | None, blue: int, orange: int) -> dict:
    return {"goals": goals, "team_scores": None if goals is None else {"blue": blue, "orange": orange}}


def capture(goals: ReplayGoals | None, frames_log: str | None = FRAMES_LOG, token: str = TOKEN) -> Capture:
    return capture_goals(goals, PLAYERS, ZETA, frames_log, token, STOPPED_AT)


# --- ReplayGoals ---

def test_reads_the_goals_from_the_plugin_status_in_the_order_they_were_scored():
    goals = ReplayGoals.from_status(status([
        {"frame": 2400, "player_name": "Atow.", "team": "orange"},
        {"frame": 1200, "player_name": "Zeta", "team": "blue"},
    ], 1, 1))

    assert goals == ReplayGoals((ZETA_GOAL, ATOW_GOAL), {"blue": 1, "orange": 1})


def test_goals_the_plugin_could_not_read_are_none_never_an_empty_list():
    assert ReplayGoals.from_status(status(None, 0, 0)) is None


def test_a_match_without_goals_is_a_valid_empty_list():
    ReplayGoals((), {"blue": 0, "orange": 0}).check()


def test_goals_listed_under_the_team_that_conceded_them_still_add_up_to_the_score():
    own_goal = ReplayGoal(2600, "Atow.", "orange")

    ReplayGoals((ZETA_GOAL, own_goal), {"blue": 2, "orange": 0}).check()


@pytest.mark.parametrize("goals, scores, message", [
    ((), {"blue": 2, "orange": 1}, r"^The replay lists 0 goals, but the score is 2-1\.$"),
    ((ZETA_GOAL,), {"blue": 1, "orange": 1}, r"lists 1 goals \(1 blue\), but the score is 1-1"),
    ((ZETA_GOAL, ATOW_GOAL, ReplayGoal(2600, "Ghost", "none")), {"blue": 1, "orange": 1},
     r"lists 3 goals \(1 blue, 1 orange, 1 none\)"),
])
def test_goals_that_dont_add_up_to_the_score_are_a_capture_problem(goals, scores, message):
    with pytest.raises(CaptureProblem, match=message):
        ReplayGoals(goals, scores).check()


@pytest.mark.parametrize("goals, scores, uncertain", [
    ((ZETA_GOAL, ATOW_GOAL), {"blue": 1, "orange": 1}, set()),
    ((ZETA_GOAL, ATOW_GOAL), {"blue": 2, "orange": 0}, {"orange"}),
    ((ZETA_GOAL, ReplayGoal(2600, "Ghost", "none")), {"blue": 1, "orange": 1}, {"none"}),
])
def test_teams_listed_with_more_goals_than_they_scored_are_uncertain(goals, scores, uncertain):
    assert ReplayGoals(goals, scores).uncertain_teams() == uncertain


# --- match_scorer ---

@pytest.mark.parametrize("goal, scorer", [
    (ZETA_GOAL, Scorer(ScorerMatch.RESOLVED, ZETA)),
    (ReplayGoal(1300, "Seikoo", "blue"), Scorer(ScorerMatch.RESOLVED, SEIKOO)),
    (ATOW_GOAL, Scorer(ScorerMatch.RESOLVED, ATOW)),
    (ReplayGoal(1300, "Zeta", "orange"), Scorer(ScorerMatch.NOT_FOUND)),
    (ReplayGoal(1300, "zeta", "blue"), Scorer(ScorerMatch.NOT_FOUND)),
    (ReplayGoal(1300, "Nobody", "blue"), Scorer(ScorerMatch.NOT_FOUND)),
])
def test_credits_a_goal_to_the_player_of_its_team_with_its_exact_name(goal, scorer):
    assert match_scorer(goal, PLAYERS, set()) == scorer


def test_a_name_two_players_of_the_team_share_is_credited_to_no_one():
    twin = ReplayPlayer("Steam|4|0", "Zeta", "blue", "steam", "4", "")

    assert match_scorer(ZETA_GOAL, (*PLAYERS, twin), set()) == Scorer(ScorerMatch.AMBIGUOUS)


def test_the_same_name_on_the_other_team_doesnt_make_it_ambiguous():
    rival = ReplayPlayer("Steam|4|0", "Zeta", "orange", "steam", "4", "")

    assert match_scorer(ZETA_GOAL, (*PLAYERS, rival), set()) == Scorer(ScorerMatch.RESOLVED, ZETA)


def test_names_are_compared_in_one_unicode_form():
    composed = ReplayPlayer("Epic|5|0", "Rémi", "orange", "epic", "", "e5")
    goal = ReplayGoal(1300, unicodedata.normalize("NFD", "Rémi"), "orange")

    assert match_scorer(goal, (*PLAYERS, composed), set()) == Scorer(ScorerMatch.RESOLVED, composed)


def test_a_goal_of_an_uncertain_team_is_credited_to_no_one():
    assert match_scorer(ATOW_GOAL, PLAYERS, {"orange"}) == Scorer(ScorerMatch.UNCERTAIN_TEAM)


# --- capture_goals ---

def test_times_and_credits_each_goal():
    result = capture(ReplayGoals((ZETA_GOAL, ATOW_GOAL), {"blue": 1, "orange": 1}))

    assert result.complete
    assert result.goals == (
        GoalEvent(1, ZETA_GOAL, Scorer(ScorerMatch.RESOLVED, ZETA), True, FrameTime(FrameTimeStatus.OK, -60.0)),
        GoalEvent(2, ATOW_GOAL, Scorer(ScorerMatch.RESOLVED, ATOW), False, FrameTime(FrameTimeStatus.OK, -20.0)),
    )
    assert result.scores == {"blue": 1, "orange": 1}
    assert result.recorded_player_goals == 1
    assert result.timing.ticks == 4


def test_a_teammates_goal_is_not_the_recorded_players():
    teammate_goal = ReplayGoal(1200, "Seikoo", "blue")

    result = capture(ReplayGoals((teammate_goal,), {"blue": 1, "orange": 0}))

    assert result.goals[0].scorer == Scorer(ScorerMatch.RESOLVED, SEIKOO)
    assert not result.goals[0].by_recorded_player
    assert result.recorded_player_goals == 0


def test_an_own_goal_keeps_its_time_but_no_goal_of_its_listed_team_is_credited():
    own_goal = ReplayGoal(2400, "Zeta", "blue")

    result = capture(ReplayGoals((ZETA_GOAL, own_goal), {"blue": 1, "orange": 1}))

    assert result.complete
    assert [event.scorer for event in result.goals] == [Scorer(ScorerMatch.UNCERTAIN_TEAM)] * 2
    assert [event.time.seconds_to_end for event in result.goals] == [-60.0, -20.0]
    assert result.recorded_player_goals == 0


def test_zero_goals_is_a_complete_capture():
    result = capture(ReplayGoals((), {"blue": 0, "orange": 0}))

    assert result.complete
    assert result.goals == ()
    assert result.recorded_player_goals == 0


def test_a_goal_without_a_time_leaves_the_capture_complete():
    late = ReplayGoal(9000, "Zeta", "blue")

    result = capture(ReplayGoals((late,), {"blue": 1, "orange": 0}))

    assert result.complete
    assert result.goals[0].time.status == FrameTimeStatus.OUTSIDE_SPAN


def test_a_stale_frames_log_is_a_capture_problem_never_zero_goals():
    result = capture(ReplayGoals((), {"blue": 0, "orange": 0}), token="newer")

    assert result == Capture(problem=result.problem)
    assert "another attempt" in result.problem
    assert result.recorded_player_goals is None


def test_a_missing_frames_log_is_a_capture_problem():
    result = capture(ReplayGoals((ZETA_GOAL,), {"blue": 1, "orange": 0}), frames_log=None)

    assert not result.complete
    assert result.goals == ()


def test_goals_the_plugin_could_not_read_are_a_capture_problem_with_the_timing_kept():
    result = capture(None)

    assert result.problem == "The AutoHighlights plugin could not read the replay's goals."
    assert result.goals == ()
    assert result.scores is None
    assert result.timing.ticks == 4


def test_goals_missing_from_the_list_are_a_capture_problem_with_the_score_kept():
    result = capture(ReplayGoals((ZETA_GOAL,), {"blue": 2, "orange": 0}))

    assert not result.complete
    assert result.goals == ()
    assert result.scores == {"blue": 2, "orange": 0}
    assert "but the score is 2-0" in result.problem


# --- events_document ---

def test_the_events_document_saves_each_goal_with_its_scorer_and_time():
    result = capture(ReplayGoals((ZETA_GOAL, ReplayGoal(9000, "Ghost", "orange")), {"blue": 1, "orange": 1}))

    document = json.loads(json.dumps(events_document(ATTEMPT, ZETA, result, 1), ensure_ascii=False))

    assert document["version"] == 1
    assert document["source"] == {
        "match_id": 7, "ballchasing_id": ATTEMPT.ballchasing_id, "replay_file": ATTEMPT.replay_file,
        "plugin_version": "1.4.0", "token": TOKEN, "record_fps": 30.0, "num_frames": 3000, "stopped_at": STOPPED_AT,
        "recorded_seconds": 100.0,
    }
    assert document["recorded_player"] == {"key": "Steam|1|0", "name": "Zeta", "team": "blue", "platform": "steam",
                                           "uid": "1", "epic_id": ""}
    assert document["capture"] == {"complete": True, "problem": None}
    assert document["team_scores"] == {"blue": 1, "orange": 1}
    assert document["goals"] == [
        {"order": 1, "frame": 1200,
         "scorer": {"name": "Zeta", "team": "blue", "match": "resolved", "player": document["recorded_player"]},
         "by_recorded_player": True, "time": {"status": "ok", "seconds_to_end": -60.0, "reason": None}},
        {"order": 2, "frame": 9000,
         "scorer": {"name": "Ghost", "team": "orange", "match": "not_found", "player": None},
         "by_recorded_player": False,
         "time": {"status": "outside_span", "seconds_to_end": None, "reason": result.goals[1].time.reason}},
    ]
    assert document["timing"]["ticks"] == 4
    assert document["recorded_player_goals"] == {"credited": 1, "ballchasing": 1}


def test_the_events_document_of_a_failed_capture_says_why_and_has_no_goals():
    document = events_document(ATTEMPT, ZETA, Capture(problem="The frames log has no samples."), None)

    assert document["capture"] == {"complete": False, "problem": "The frames log has no samples."}
    assert document["goals"] == []
    assert document["team_scores"] is None
    assert document["timing"] is None
    assert document["recorded_player_goals"] == {"credited": None, "ballchasing": None}


# --- goal_capture ---

def test_the_db_gets_each_goal_with_its_scorer_and_time():
    teammate_goal = ReplayGoal(2400, "Seikoo", "blue")
    ghost_goal = ReplayGoal(9000, "Ghost", "orange")
    result = capture(ReplayGoals((ZETA_GOAL, teammate_goal, ghost_goal), {"blue": 2, "orange": 1}))

    goals = goal_capture(result, TOKEN)

    assert goals == GoalCapture(TOKEN, 1, (
        ReplayEvent(1, 1200, "Zeta", "blue", ScorerMatch.RESOLVED, ZETA, True, FrameTimeStatus.OK, -60.0),
        ReplayEvent(2, 2400, "Seikoo", "blue", ScorerMatch.RESOLVED, SEIKOO, False, FrameTimeStatus.OK, -20.0),
        ReplayEvent(3, 9000, "Ghost", "orange", ScorerMatch.NOT_FOUND, None, False, FrameTimeStatus.OUTSIDE_SPAN,
                    None, result.goals[2].time.reason),
    ))


def test_the_db_gets_a_capture_problem_without_goals():
    goals = goal_capture(Capture(problem="The frames log has no samples."), TOKEN)

    assert goals == GoalCapture(TOKEN, 1, (), "The frames log has no samples.")
