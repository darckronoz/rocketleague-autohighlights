"""The replay's goals: who scored each one, and when it happens in the video, for the shorts."""

import unicodedata
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Self

from autohighlights_common.highlights import GoalCapture, GoalScore, ReplayEvent, ReplayPlayer, ScorerMatch

from errors import CaptureProblem
from video_log import FrameTime, TimingDiagnostics, frame_time, read_frame_log, timing_diagnostics

TEAMS = ("blue", "orange")
EVENTS_SUFFIX = ".events.json"
EVENTS_VERSION = 1


@dataclass(frozen=True)
class ReplayGoal:
    """A goal as the replay's header lists it: the replay frame it was scored on, and the scorer's name and team as the
    game shows them."""

    frame: int
    player_name: str
    team: str


@dataclass(frozen=True)
class ReplayGoals:
    """The replay's goals, in the order they were scored, and its final score."""

    goals: tuple[ReplayGoal, ...]
    scores: dict[str, int]

    @classmethod
    def from_status(cls, status: dict) -> Self | None:
        """The goals in the AutoHighlights plugin's status, or None if it could not read them."""
        if status["goals"] is None or status["team_scores"] is None:
            return None
        goals = (ReplayGoal(goal["frame"], goal["player_name"], goal["team"]) for goal in status["goals"])
        return cls(tuple(sorted(goals, key=lambda goal: goal.frame)),
                   {team: status["team_scores"][team] for team in TEAMS})

    def check(self) -> None:
        """Raise CaptureProblem unless the replay lists as many goals as the score has: a list missing goals must never
        pass for a match without them. Each team's goals need not add up to its score: see `uncertain_teams`."""
        if len(self.goals) != sum(self.scores.values()):
            counted = Counter(goal.team for goal in self.goals)
            listed = ", ".join(f"{count} {team}" for team, count in counted.items())
            score = "-".join(str(self.scores[team]) for team in TEAMS)
            raise CaptureProblem(f"The replay lists {len(self.goals)} goals{f' ({listed})' if listed else ''}, "
                                 f"but the score is {score}.")

    def uncertain_teams(self) -> set[str]:
        """The teams listed with more goals than they scored, as an own goal may be listed under the team that conceded
        it. Which of their goals that is can't be told, so none of them is credited to anyone."""
        counted = Counter(goal.team for goal in self.goals)
        return {team for team, count in counted.items() if count > self.scores.get(team, 0)}


@dataclass(frozen=True)
class Scorer:
    """The replay player a goal is credited to: only set when resolved."""

    match: ScorerMatch
    player: ReplayPlayer | None = None


def match_scorer(goal: ReplayGoal, players: Sequence[ReplayPlayer], uncertain_teams: Collection[str]) -> Scorer:
    """The player who scored `goal`: the one player of its team with its scorer's exact name, in Unicode's NFC form.
    The replay lists no account for a goal, so nothing else tells who scored it."""
    if goal.team in uncertain_teams:
        return Scorer(ScorerMatch.UNCERTAIN_TEAM)
    name = unicodedata.normalize("NFC", goal.player_name)
    found = [player for player in players
             if player.team == goal.team and unicodedata.normalize("NFC", player.name) == name]
    if len(found) == 1:
        return Scorer(ScorerMatch.RESOLVED, found[0])
    return Scorer(ScorerMatch.AMBIGUOUS if found else ScorerMatch.NOT_FOUND)


@dataclass(frozen=True)
class GoalEvent:
    """A goal of the replay, numbered from 1 in the order they were scored: who scored it, whether that is the recorded
    player, and when it happens in the video."""

    order: int
    goal: ReplayGoal
    scorer: Scorer
    by_recorded_player: bool
    time: FrameTime


@dataclass(frozen=True)
class Capture:
    """What the renderer got of the replay's goals. With a problem, its goals can't be trusted, and zero goals doesn't
    mean the match had none."""

    goals: tuple[GoalEvent, ...] = ()
    problem: str | None = None
    scores: dict[str, int] | None = None
    timing: TimingDiagnostics | None = None

    @property
    def complete(self) -> bool:
        return self.problem is None

    @property
    def recorded_player_goals(self) -> int | None:
        """How many goals are credited to the recorded player, or None if the goals can't be trusted."""
        return sum(event.by_recorded_player for event in self.goals) if self.complete else None


def capture_goals(goals: ReplayGoals | None, players: Sequence[ReplayPlayer], recorded: ReplayPlayer,
                  frames_log: str | None, token: str, stopped_at: float) -> Capture:
    """The goals of the replay the plugin listed when it loaded, each credited to one of its `players` and timed on
    the video through the frames log of the attempt released with `token`. `recorded` is the player whose view was
    recorded, and `stopped_at` the unix time OBS was asked to stop recording."""
    try:
        ticks = read_frame_log(frames_log, token, stopped_at)
    except CaptureProblem as problem:
        return Capture(problem=str(problem))
    timing = timing_diagnostics(ticks, stopped_at)
    try:
        if goals is None:
            raise CaptureProblem("The AutoHighlights plugin could not read the replay's goals.")
        goals.check()
    except CaptureProblem as problem:
        return Capture(problem=str(problem), scores=goals.scores if goals else None, timing=timing)
    uncertain = goals.uncertain_teams()
    events = []
    for order, goal in enumerate(goals.goals, start=1):
        scorer = match_scorer(goal, players, uncertain)
        by_recorded = scorer.player is not None and scorer.player.key == recorded.key
        events.append(GoalEvent(order, goal, scorer, by_recorded, frame_time(ticks, goal.frame, stopped_at)))
    return Capture(tuple(events), scores=goals.scores, timing=timing)


@dataclass(frozen=True)
class Attempt:
    """The render attempt whose video the goals are timed on."""

    match_id: int
    ballchasing_id: str
    # Its name only: the folder it was in is the renderer's machine's.
    replay_file: str
    plugin_version: str
    # The attempt's token, which its frames log starts with.
    token: str
    record_fps: float
    num_frames: int
    # The unix time OBS was asked to stop recording, where the video ends.
    stopped_at: float
    # How long OBS reports the video to be.
    recorded_seconds: float


def events_document(attempt: Attempt, recorded: ReplayPlayer, capture: Capture,
                    ballchasing_goals: int | None) -> dict:
    """The match's events file: the goals of `capture` in the video of `attempt`. `ballchasing_goals` is how many goals
    ballchasing counts for the recorded player, to compare with the goals credited to them."""
    return {
        "version": EVENTS_VERSION,
        "source": asdict(attempt),
        "recorded_player": asdict(recorded),
        "capture": {"complete": capture.complete, "problem": capture.problem},
        "team_scores": capture.scores,
        "goals": [{
            "order": event.order,
            "frame": event.goal.frame,
            "scorer": {
                "name": event.goal.player_name,
                "team": event.goal.team,
                "match": event.scorer.match,
                "player": asdict(event.scorer.player) if event.scorer.player else None,
            },
            "by_recorded_player": event.by_recorded_player,
            "time": asdict(event.time),
        } for event in capture.goals],
        "timing": asdict(capture.timing) if capture.timing else None,
        "recorded_player_goals": {"credited": capture.recorded_player_goals, "ballchasing": ballchasing_goals},
    }


def goal_capture(capture: Capture, token: str,
                 scores: Mapping[int, GoalScore | CaptureProblem] | None = None) -> GoalCapture:
    """`capture` as the DB saves it, for the render attempt released with `token`. `scores` has each goal's score, or
    why it has none, by its order."""
    scores = scores or {}
    return GoalCapture(token, EVENTS_VERSION, tuple(
        ReplayEvent(
            order=event.order,
            frame=event.goal.frame,
            scorer_name=event.goal.player_name,
            scorer_team=event.goal.team,
            scorer_match=event.scorer.match,
            scorer=event.scorer.player,
            by_recorded_player=event.by_recorded_player,
            time_status=event.time.status,
            seconds_to_end=event.time.seconds_to_end,
            time_reason=event.time.reason,
            score=score if isinstance(score, GoalScore) else None,
            score_problem=str(score) if isinstance(score, CaptureProblem) else None,
        )
        for event in capture.goals
        for score in (scores.get(event.order),)
    ), capture.problem)
