"""The "Top 20 goals" videos, each one made of the best goals of the uploaded videos, as the `tops` and `top_goals`
tables store them."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from autohighlights_common.database import Database
from autohighlights_common.highlights import EVENT_COLUMNS, EventType, ReplayEvent, to_event
from autohighlights_common.matches import MatchStatus, Player
from autohighlights_common.videos import VideoStatus

# Held while a top is picked or filled, so two processes never do it at once.
PICK_LOCK = "top-pick"
# The goals a top may take: scored, of their match's current render, in a video YouTube has with its thumbnail, and in
# no top yet. A goal is told by its match and its number there, as a match rendered again gets new rows for the same
# goals.
USABLE_GOALS = f"""
    FROM replay_events
    JOIN matches ON matches.id = replay_events.match_id AND matches.render_token = replay_events.render_token
    JOIN videos ON videos.id = matches.video_id
    WHERE replay_events.event_type = '{EventType.GOAL}' AND replay_events.points IS NOT NULL
      AND matches.status = '{MatchStatus.RENDERED}' AND matches.goal_capture_problem IS NULL
      AND videos.youtube_video_id IS NOT NULL AND videos.thumbnail_set
      AND videos.status IN ('{VideoStatus.EDITED}', '{VideoStatus.UPLOADED}', '{VideoStatus.CLEANED}')
      AND NOT EXISTS (
          SELECT 1 FROM top_goals JOIN replay_events AS used ON used.id = top_goals.event_id
          WHERE used.match_id = replay_events.match_id AND used.event_type = replay_events.event_type
            AND used.event_order = replay_events.event_order)
"""


@dataclass(frozen=True)
class TopGoal:
    """A goal of a top. `popularity` is its scorer's position in the scraper's list of players when it was picked, from
    1, or None if they weren't in it."""

    event: ReplayEvent
    match_id: int
    played_at: datetime
    popularity: int | None

    def __post_init__(self) -> None:
        if self.event.score is None or self.event.id is None:
            raise ValueError("A top only has saved goals with a score.")


@dataclass(frozen=True)
class Top:
    """A top, with its number in the series and how many goals it needs. `goals` are those it shows, the best one, in
    place 1, first. `replacements`, best first too, take the places of those dropped."""

    id: int
    number: int
    goal_count: int
    goals: tuple[TopGoal, ...]
    replacements: tuple[TopGoal, ...] = ()

    @property
    def missing(self) -> int:
        """How many goals it lacks: some were dropped, and no replacement is left."""
        return self.goal_count - len(self.goals)

    @property
    def complete(self) -> bool:
        return self.missing == 0


def best_goals_first(goals: Iterable[TopGoal]) -> list[TopGoal]:
    """The goals from the best one: those of listed players before any other, then by points, then by how popular the
    scorer is, then the higher hit, then the most recent."""

    def rank(goal: TopGoal) -> tuple:
        score = goal.event.score
        return (goal.popularity is None, -score.points, goal.popularity or 0, -score.height,
                -goal.played_at.timestamp(), -goal.event.order, -goal.event.id)

    return sorted(goals, key=rank)


def popularity_of(goal: ReplayEvent, recorded: Player, listed: Sequence[Player]) -> int | None:
    """The position of the goal's scorer in `listed`, from 1, by their account, or None if they aren't in it. The
    account of `recorded`, the player whose view the match recorded, tells them on the platforms whose IDs the game
    doesn't give."""
    for position, player in enumerate(listed, start=1):
        if ((goal.scorer is not None and goal.scorer.has_account(player.account))
                or (goal.by_recorded_player and recorded.account == player.account)):
            return position
    return None


class TopRepository(Database):
    """The tops and their goals. Only one top is unfinished at a time: the next one is picked once YouTube has it."""

    def count_usable_goals(self) -> int:
        """How many goals wait for a top."""
        return self._connection.execute(f"SELECT count(*) {USABLE_GOALS}").fetchone()[0]

    def unfinished_top(self) -> Top | None:
        """The top YouTube doesn't have yet, or None."""
        row = self._connection.execute("SELECT id, number, goal_count FROM tops WHERE uploaded_at IS NULL").fetchone()
        if row is None:
            return None
        top_id, number, goal_count = row
        goals = best_goals_first(self._goals_of(top_id))
        return Top(top_id, number, goal_count, tuple(goals[:goal_count]), tuple(goals[goal_count:]))

    def next_top(self, goal_count: int, listed: Sequence[Player]) -> Top | None:
        """The top to make now, or None if none is due.

        The unfinished one, if any, keeps its goals, whatever `goal_count` and `listed` are now. If it lacks some, it
        takes only as many of the best usable goals, so it is complete unless there are too few.

        Otherwise, once `goal_count` goals are usable, a new top with all of them: the best ones have a place, and the
        rest are its replacements, which no later top takes. `listed` is the scraper's list, the most popular player
        first."""
        with self._connection.transaction():
            self._connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PICK_LOCK,))
            top = self.unfinished_top()
            if top is not None and top.complete:
                return top
            usable = best_goals_first(self._usable_goals(listed))
            if top is not None:
                self._add_goals(top.id, usable[:top.missing])
            elif len(usable) >= goal_count:
                top_id = self._connection.execute(
                    "INSERT INTO tops (number, goal_count) SELECT coalesce(max(number), 0) + 1, %s FROM tops "
                    "RETURNING id",
                    (goal_count,),
                ).fetchone()[0]
                self._add_goals(top_id, usable)
            return self.unfinished_top()

    def drop_goal(self, top_id: int, event_id: int, reason: str) -> None:
        """Take a goal that can't be used out of the unfinished top, and say why: the next one takes its place, and
        those below move up. Raises LookupError unless the goal is in it."""
        dropped = self._connection.execute(
            """
            UPDATE top_goals SET drop_reason = %s FROM tops
            WHERE tops.id = top_goals.top_id AND tops.uploaded_at IS NULL AND tops.id = %s
              AND top_goals.event_id = %s AND top_goals.drop_reason IS NULL
            """,
            (reason, top_id, event_id),
        ).rowcount
        if dropped != 1:
            raise LookupError(f"Goal {event_id} is not in an unfinished top {top_id}.")

    def mark_uploaded(self, top_id: int) -> None:
        """Record that YouTube has the top, so the next one can be picked. Raises LookupError unless it is
        unfinished."""
        updated = self._connection.execute(
            "UPDATE tops SET uploaded_at = now() WHERE id = %s AND uploaded_at IS NULL", (top_id,),
        ).rowcount
        if updated != 1:
            raise LookupError(f"Top {top_id} does not exist or is already uploaded.")

    def _usable_goals(self, listed: Sequence[Player]) -> list[TopGoal]:
        rows = self._connection.execute(
            f"SELECT matches.id, matches.played_at, videos.player, {EVENT_COLUMNS} {USABLE_GOALS}",
        ).fetchall()
        goals = [(match_id, played_at, Player.from_dict(player), to_event(*event))
                 for match_id, played_at, player, *event in rows]
        return [TopGoal(event, match_id, played_at, popularity_of(event, recorded, listed))
                for match_id, played_at, recorded, event in goals]

    def _goals_of(self, top_id: int) -> list[TopGoal]:
        """The top's goals that weren't dropped."""
        rows = self._connection.execute(
            f"""
            SELECT matches.id, matches.played_at, top_goals.popularity, {EVENT_COLUMNS}
            FROM top_goals
            JOIN replay_events ON replay_events.id = top_goals.event_id
            JOIN matches ON matches.id = replay_events.match_id
            WHERE top_goals.top_id = %s AND top_goals.drop_reason IS NULL
            """,
            (top_id,),
        ).fetchall()
        return [TopGoal(to_event(*event), match_id, played_at, popularity)
                for match_id, played_at, popularity, *event in rows]

    def _add_goals(self, top_id: int, goals: Iterable[TopGoal]) -> None:
        with self._connection.cursor() as cursor:
            cursor.executemany("INSERT INTO top_goals (top_id, event_id, popularity) VALUES (%s, %s, %s)",
                               [(top_id, goal.event.id, goal.popularity) for goal in goals])
