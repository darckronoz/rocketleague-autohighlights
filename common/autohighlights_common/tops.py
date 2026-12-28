"""The "Top 20 goals" videos, each one made of the best goals of the uploaded videos, as the `tops` and `top_goals`
tables store them."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from autohighlights_common.database import Database
from autohighlights_common.highlights import EVENT_COLUMNS, EventType, ReplayEvent, to_event
from autohighlights_common.matches import Account, MatchPlayer, MatchStatus, Player, shown_name, shown_players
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


# The columns `_to_goal` reads after a goal's popularity and its start.
GOAL_COLUMNS = ("matches.id, matches.ballchasing_id, matches.download_url, matches.played_at, matches.replay_players, "
                f"videos.player, {EVENT_COLUMNS}")


class ClipView(StrEnum):
    """The clips a top shows of each goal, in the order they play."""

    # From the scorer's view, at normal speed.
    PLAYER = "player"
    # From the director camera, in slow motion around the scorer's last hit and around the goal.
    REPLAY = "replay"


@dataclass(frozen=True)
class TopClip:
    """A clip of a goal, as recorded: its file and, from the scorer's view, its boost log, as names in folders.renders.
    What to show of it goes from `start_to_end` to `stop_to_end`, with the goal at `goal_to_end`, all in seconds counted
    back from the end of the file. So is `hit_to_end`, the scorer's last hit before the goal: only the scorer's view has
    it, and it is None if the game missed it."""

    video: str
    boost: str | None
    start_to_end: float
    goal_to_end: float
    stop_to_end: float
    hit_to_end: float | None = None


@dataclass(frozen=True)
class TopGoal:
    """A goal of a top, and its match's replay: its ballchasing ID and where to download it. `popularity` is its
    scorer's position in the scraper's list of players when it was picked, from 1, or None if they weren't in it.
    `players` are its match's, in the order of the boost logs, and `recorded` is the one whose view the match recorded,
    or None if no video has the match any more. `start_seconds` is when the goal starts in the top's edited video, or
    None if the video doesn't show it."""

    event: ReplayEvent
    match_id: int
    ballchasing_id: UUID
    download_url: str
    played_at: datetime
    popularity: int | None
    players: tuple[MatchPlayer, ...] = ()
    recorded: Player | None = None
    start_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.event.score is None or self.event.id is None:
            raise ValueError("A top only has saved goals with a score.")


@dataclass(frozen=True)
class Top:
    """A top, with its number in the series and how many goals it needs. `goals` are those it shows, the best one, in
    place 1, first. `replacements`, best first too, take the places of those dropped. `video` is the last edited video's
    file name in folders.edits, if any. `title`, `description` and `thumbnail`, its file name in folders.thumbnails, are
    what that video goes to YouTube with: all three, or None until the metadata job makes them."""

    id: int
    number: int
    goal_count: int
    goals: tuple[TopGoal, ...]
    replacements: tuple[TopGoal, ...] = ()
    video: str | None = None
    title: str | None = None
    description: str | None = None
    thumbnail: str | None = None

    @property
    def missing(self) -> int:
        """How many goals it lacks: some were dropped, and no replacement is left."""
        return self.goal_count - len(self.goals)

    @property
    def complete(self) -> bool:
        return self.missing == 0

    @property
    def edited(self) -> bool:
        """Whether its video shows every goal that has a place now. A goal dropped since gave its place to one that the
        video lacks."""
        return self.video is not None and all(goal.start_seconds is not None for goal in self.goals)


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


def scorer_view(goal: TopGoal, listed_names: Mapping[Account, str]) -> tuple[MatchPlayer, ...]:
    """The players of the goal's match, in the same order, each with the name the channel gives them, and the goal's
    scorer as the POV. No one is the POV if the scorer can't be told from another player."""
    if goal.recorded is not None:
        players = shown_players(goal.recorded, goal.players, listed_names)
    else:
        players = tuple(replace(player, name=shown_name(player.account, player.name, listed_names))
                        for player in goal.players)
    position = _scorer_position(goal)
    return tuple(replace(player, name=scorer_name(goal, listed_names), pov=True) if index == position
                 else replace(player, pov=False) for index, player in enumerate(players))


def scorer_name(goal: TopGoal, listed_names: Mapping[Account, str]) -> str:
    """The name the channel gives the goal's scorer: the one the scraper's list gives their account, else the one the
    game shows."""
    event = goal.event
    if event.by_recorded_player and goal.recorded is not None and goal.recorded.account in listed_names:
        return listed_names[goal.recorded.account]
    if event.scorer is not None:
        for account, name in listed_names.items():
            if event.scorer.has_account(account):
                return name
    return event.scorer_name


def _scorer_position(goal: TopGoal) -> int | None:
    """Where the goal's scorer is in its match's players: by their account, or else by a unique name on their team, as
    not every player's account is known."""
    event = goal.event
    if event.scorer is not None:
        for index, player in enumerate(goal.players):
            if event.scorer.has_account(player.account):
                return index
    same_name = [index for index, player in enumerate(goal.players)
                 if (player.name, player.team) == (event.scorer_name, event.scorer_team)]
    return same_name[0] if len(same_name) == 1 else None


class TopRepository(Database):
    """The tops and their goals. Only one top is unfinished at a time: the next one is picked once YouTube has it."""

    def count_usable_goals(self) -> int:
        """How many goals wait for a top."""
        return self._connection.execute(f"SELECT count(*) {USABLE_GOALS}").fetchone()[0]

    def unfinished_top(self) -> Top | None:
        """The top YouTube doesn't have yet, or None."""
        row = self._connection.execute(
            "SELECT id, number, goal_count, video, title, description, thumbnail FROM tops "
            "WHERE uploaded_at IS NULL").fetchone()
        if row is None:
            return None
        top_id, number, goal_count, *made = row
        goals = best_goals_first(self._goals_of(top_id))
        return Top(top_id, number, goal_count, tuple(goals[:goal_count]), tuple(goals[goal_count:]), *made)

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

    def drop_match_goals(self, top_id: int, match_id: int, reason: str) -> int:
        """`drop_goal` with every goal of the match the top still has, as when its replay is gone. Returns how many
        there were."""
        return self._connection.execute(
            """
            UPDATE top_goals SET drop_reason = %s FROM tops, replay_events
            WHERE tops.id = top_goals.top_id AND tops.uploaded_at IS NULL AND tops.id = %s
              AND replay_events.id = top_goals.event_id AND replay_events.match_id = %s
              AND top_goals.drop_reason IS NULL
            """,
            (reason, top_id, match_id),
        ).rowcount

    def add_render_attempt(self, event_id: int) -> int:
        """Count a failed try at recording a top's goal and return how many there have been. Raises LookupError if the
        goal is in no top."""
        row = self._connection.execute(
            "UPDATE top_goals SET render_attempts = render_attempts + 1 WHERE event_id = %s RETURNING render_attempts",
            (event_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Goal {event_id} is in no top.")
        return row[0]

    def save_clip(self, event_id: int, view: ClipView, clip: TopClip) -> None:
        """Save a clip of a top's goal, in place of the one it had, if any."""
        self._connection.execute(
            """
            INSERT INTO top_clips (event_id, view, video, boost, start_to_end, goal_to_end, stop_to_end, hit_to_end)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (event_id, view) DO UPDATE
            SET video = excluded.video, boost = excluded.boost, start_to_end = excluded.start_to_end,
                goal_to_end = excluded.goal_to_end, stop_to_end = excluded.stop_to_end,
                hit_to_end = excluded.hit_to_end, created_at = now()
            """,
            (event_id, view.value, clip.video, clip.boost, clip.start_to_end, clip.goal_to_end, clip.stop_to_end,
             clip.hit_to_end),
        )

    def clips(self, top_id: int) -> dict[tuple[int, ClipView], TopClip]:
        """The clips recorded of the top's goals, dropped or not, by the goal's event ID and the view."""
        rows = self._connection.execute(
            """
            SELECT top_clips.event_id, view, video, boost, start_to_end, goal_to_end, stop_to_end, hit_to_end
            FROM top_clips JOIN top_goals ON top_goals.event_id = top_clips.event_id
            WHERE top_goals.top_id = %s
            """,
            (top_id,),
        ).fetchall()
        return {(event_id, ClipView(view)): TopClip(*clip) for event_id, view, *clip in rows}

    def forget_clip(self, event_id: int, view: ClipView) -> None:
        """Forget a clip that can't be used, so the renderer records it again."""
        self._connection.execute("DELETE FROM top_clips WHERE event_id = %s AND view = %s", (event_id, view.value))

    def mark_edited(self, top_id: int, video: str, starts: Mapping[int, float]) -> None:
        """Save the unfinished top's edited video, as its file name in folders.edits, and when each goal it shows
        starts in it, in seconds, by the goal's event ID. They replace those of an earlier edit, whose title,
        description and thumbnail are forgotten. Raises LookupError unless the top is unfinished and has every one of
        the goals."""
        with self._connection.transaction():
            updated = self._connection.execute(
                "UPDATE tops SET video = %s, title = NULL, description = NULL, thumbnail = NULL "
                "WHERE id = %s AND uploaded_at IS NULL", (video, top_id),
            ).rowcount
            if updated != 1:
                raise LookupError(f"Top {top_id} does not exist or is already uploaded.")
            self._connection.execute("UPDATE top_goals SET start_seconds = NULL WHERE top_id = %s", (top_id,))
            for event_id, seconds in starts.items():
                saved = self._connection.execute(
                    "UPDATE top_goals SET start_seconds = %s WHERE top_id = %s AND event_id = %s AND drop_reason IS NULL",
                    (seconds, top_id, event_id),
                ).rowcount
                if saved != 1:
                    raise LookupError(f"Goal {event_id} is not in top {top_id}.")

    def set_metadata(self, top_id: int, title: str, description: str, thumbnail: str) -> None:
        """Save what the unfinished top's edited video goes to YouTube with, `thumbnail` as its file name in
        folders.thumbnails, in place of what it had. Raises LookupError unless the top is unfinished and edited."""
        updated = self._connection.execute(
            "UPDATE tops SET title = %s, description = %s, thumbnail = %s "
            "WHERE id = %s AND uploaded_at IS NULL AND video IS NOT NULL", (title, description, thumbnail, top_id),
        ).rowcount
        if updated != 1:
            raise LookupError(f"Top {top_id} does not exist, has no video or is already uploaded.")

    def mark_uploaded(self, top_id: int) -> None:
        """Record that YouTube has the top, so the next one can be picked. Raises LookupError unless it is
        unfinished."""
        updated = self._connection.execute(
            "UPDATE tops SET uploaded_at = now() WHERE id = %s AND uploaded_at IS NULL", (top_id,),
        ).rowcount
        if updated != 1:
            raise LookupError(f"Top {top_id} does not exist or is already uploaded.")

    def _usable_goals(self, listed: Sequence[Player]) -> list[TopGoal]:
        rows = self._connection.execute(f"SELECT {GOAL_COLUMNS} {USABLE_GOALS}").fetchall()
        goals = [_to_goal(None, None, *row) for row in rows]
        return [replace(goal, popularity=popularity_of(goal.event, goal.recorded, listed)) for goal in goals]

    def _goals_of(self, top_id: int) -> list[TopGoal]:
        """The top's goals that weren't dropped."""
        rows = self._connection.execute(
            f"""
            SELECT top_goals.popularity, top_goals.start_seconds, {GOAL_COLUMNS}
            FROM top_goals
            JOIN replay_events ON replay_events.id = top_goals.event_id
            JOIN matches ON matches.id = replay_events.match_id
            LEFT JOIN videos ON videos.id = matches.video_id
            WHERE top_goals.top_id = %s AND top_goals.drop_reason IS NULL
            """,
            (top_id,),
        ).fetchall()
        return [_to_goal(*row) for row in rows]

    def _add_goals(self, top_id: int, goals: Iterable[TopGoal]) -> None:
        with self._connection.cursor() as cursor:
            cursor.executemany("INSERT INTO top_goals (top_id, event_id, popularity) VALUES (%s, %s, %s)",
                               [(top_id, goal.event.id, goal.popularity) for goal in goals])


def _to_goal(popularity: int | None, start_seconds: float | None, match_id: int, ballchasing_id: UUID,
             download_url: str, played_at: datetime, players: list[dict] | None, recorded: dict | None,
             *event) -> TopGoal:
    return TopGoal(to_event(*event), match_id, ballchasing_id, download_url, played_at, popularity,
                   tuple(MatchPlayer.from_dict(player) for player in players or ()),
                   Player.from_dict(recorded) if recorded else None, start_seconds)
