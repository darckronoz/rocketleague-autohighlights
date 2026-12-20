"""The replay's goals, and when each one happens in the video, for the shorts."""

from collections import Counter
from dataclasses import dataclass
from typing import Self

from errors import CaptureProblem
from video_log import FrameTime, TimingDiagnostics, frame_time, read_frame_log, timing_diagnostics

TEAMS = ("blue", "orange")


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
        """Raise CaptureProblem unless each team has as many goals as its score: a list missing goals must never pass
        for a match without them."""
        counted = Counter(goal.team for goal in self.goals)
        if any(counted[team] != self.scores[team] for team in TEAMS) or len(self.goals) != sum(self.scores.values()):
            listed = ", ".join(f"{counted[team]} {team}" for team in TEAMS)
            score = "-".join(str(self.scores[team]) for team in TEAMS)
            raise CaptureProblem(f"The replay lists {len(self.goals)} goals ({listed}), but the score is {score}.")


@dataclass(frozen=True)
class GoalEvent:
    """A goal of the replay, numbered from 1 in the order they were scored, and when it happens in the video."""

    order: int
    goal: ReplayGoal
    time: FrameTime


@dataclass(frozen=True)
class Capture:
    """What the renderer got of the replay's goals. With a problem, its goals can't be trusted, and zero goals doesn't
    mean the match had none."""

    goals: tuple[GoalEvent, ...] = ()
    problem: str | None = None
    timing: TimingDiagnostics | None = None

    @property
    def complete(self) -> bool:
        return self.problem is None


def capture_goals(goals: ReplayGoals | None, frames_log: str | None, token: str, stopped_at: float) -> Capture:
    """The goals of the replay the plugin listed when it loaded, each timed on the video through the frames log of the
    attempt released with `token`. `stopped_at` is the unix time OBS was asked to stop recording."""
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
        return Capture(problem=str(problem), timing=timing)
    events = tuple(GoalEvent(order, goal, frame_time(ticks, goal.frame, stopped_at))
                   for order, goal in enumerate(goals.goals, start=1))
    return Capture(events, timing=timing)
