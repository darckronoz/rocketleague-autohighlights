"""The "Top 20 goals" videos, each one made of the best goals of the uploaded videos, as the `tops` and `top_goals`
tables store them."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from autohighlights_common.database import Database
from autohighlights_common.highlights import EVENT_COLUMNS, EventType, ReplayEvent, to_event
from autohighlights_common.matches import Account, MatchPlayer, MatchStatus, Player, shown_name, shown_players
from autohighlights_common.repository import taken_slots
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


# The columns `_to_goal` reads after a goal's popularity, its start and its failed tries.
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
    # How many times recording it failed.
    render_attempts: int = 0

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


class TopStep(StrEnum):
    """What a top needs next, in order."""

    RECORD = "record"
    EDIT = "edit"
    METADATA = "metadata"
    UPLOAD = "upload"


@dataclass(frozen=True)
class TopProgress:
    """The top to work on, and how far it is: each run of a job that gets it further changes at least one of these. `id`
    is None while the top is due but not picked yet."""

    number: int
    step: TopStep
    id: int | None = None
    # The clips that the goals with a place lack.
    missing_clips: int = 0
    # The failed tries at recording its goals, and the goals dropped.
    failed_tries: int = 0
    dropped: int = 0
    # Whether YouTube has it, and it only lacks its thumbnail.
    on_youtube: bool = False


@dataclass(frozen=True)
class TopUpload:
    """A top with its video, title, description and thumbnail, and how far its upload got, as a PendingUpload."""

    id: int
    number: int
    title: str
    description: str
    # File names in folders.edits and folders.thumbnails.
    video: str
    thumbnail: str
    publish_at: datetime | None = None
    session_uri: str | None = None
    youtube_id: str | None = None

    @property
    def label(self) -> str:
        return top_label(self.number)


@dataclass(frozen=True)
class ProcessingTop:
    """A top that YouTube has, with its thumbnail, waiting for YouTube to finish processing it."""

    id: int
    number: int
    youtube_id: str

    @property
    def label(self) -> str:
        return top_label(self.number)


@dataclass(frozen=True)
class FinishedTop:
    """A top YouTube finished processing, or could not process, whose files nothing needs any more. `clips` are the
    file names recorded of its goals, dropped or not, in folders.renders."""

    id: int
    number: int
    failed: bool
    clips: tuple[str, ...]
    video: str
    thumbnail: str

    @property
    def label(self) -> str:
        return top_label(self.number)


@dataclass(frozen=True)
class TopCounts:
    """How many goals wait for a top, and how many tops YouTube is processing, has, or could not process."""

    usable_goals: int
    processing: int
    uploaded: int
    failed: int


def top_label(number: int) -> str:
    return f"top {number}"


def clip_prefix(top_id: int) -> str:
    """What the name of every clip file of the top starts with."""
    return f"top{top_id}-"


def clip_stem(top_id: int, event_id: int, view: ClipView) -> str:
    """The name of the files of a goal's clip, without their suffix."""
    return f"{clip_prefix(top_id)}{event_id}-{view}"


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

    def next_top(self, goal_count: int, goals_to_pick_from: int, listed: Sequence[Player]) -> Top | None:
        """The top to make now, or None if none is due.

        The unfinished one, if any, keeps its goals, whatever `goal_count` and `listed` are now. If it lacks some, it
        takes only as many of the best usable goals, so it is complete unless there are too few.

        Otherwise, once `goals_to_pick_from` goals are usable, a new top with all of them: the best `goal_count` have a
        place, and the rest are its replacements, which no later top takes. `listed` is the scraper's list, the most popular player
        first."""
        with self._connection.transaction():
            self._connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PICK_LOCK,))
            top = self.unfinished_top()
            if top is not None and top.complete:
                return top
            usable = best_goals_first(self._usable_goals(listed))
            if top is not None:
                self._add_goals(top.id, usable[:top.missing])
            elif len(usable) >= max(goal_count, goals_to_pick_from):
                top_id = self._connection.execute(
                    "INSERT INTO tops (number, goal_count) SELECT coalesce(max(number), 0) + 1, %s FROM tops "
                    "RETURNING id",
                    (goal_count,),
                ).fetchone()[0]
                self._add_goals(top_id, usable)
            return self.unfinished_top()

    def progress(self, goals_to_pick_from: int) -> TopProgress | None:
        """What the top to work on needs next, or None if none is due, or if the unfinished one waits for more goals. A
        top YouTube has without its thumbnail comes first."""
        row = self._connection.execute(
            "SELECT number, id FROM tops WHERE uploaded_at IS NOT NULL AND NOT thumbnail_set AND error IS NULL "
            "ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            return TopProgress(row[0], TopStep.UPLOAD, row[1], on_youtube=True)
        top = self.unfinished_top()
        if top is None:
            if self.count_usable_goals() < goals_to_pick_from:
                return None
            number = self._connection.execute("SELECT coalesce(max(number), 0) + 1 FROM tops").fetchone()[0]
            return TopProgress(number, TopStep.RECORD)
        clips = self.clips(top.id)
        missing = sum((goal.event.id, view) not in clips for goal in top.goals for view in ClipView)
        if missing or not top.complete:
            step = TopStep.RECORD
            if not missing and not self.count_usable_goals():
                return None
        elif not top.edited:
            step = TopStep.EDIT
        else:
            step = TopStep.METADATA if top.title is None else TopStep.UPLOAD
        tries, dropped = self._connection.execute(
            "SELECT coalesce(sum(render_attempts), 0), count(drop_reason) FROM top_goals WHERE top_id = %s",
            (top.id,)).fetchone()
        return TopProgress(top.number, step, top.id, missing, tries, dropped)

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
        description, thumbnail and upload in progress are forgotten. Raises LookupError unless the top is unfinished and has every one of
        the goals."""
        with self._connection.transaction():
            updated = self._connection.execute(
                "UPDATE tops SET video = %s, title = NULL, description = NULL, thumbnail = NULL, "
                "publish_at = NULL, upload_session_uri = NULL WHERE id = %s AND uploaded_at IS NULL", (video, top_id),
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

    # --- The uploader, which uses the methods MatchRepository has for the videos ---

    def next_upload(self) -> TopUpload | None:
        """The top to upload, or to give its thumbnail, which comes first."""
        top = self.unfinished_top()
        row = self._connection.execute(
            """
            SELECT id, number, title, description, video, thumbnail, publish_at, upload_session_uri, youtube_video_id
            FROM tops
            WHERE title IS NOT NULL AND NOT thumbnail_set AND error IS NULL AND (uploaded_at IS NOT NULL OR id = %s)
            ORDER BY id
            LIMIT 1
            """,
            (top.id if top and top.complete and top.edited else None,),
        ).fetchone()
        return TopUpload(*row) if row else None

    def taken_slots(self, since: datetime) -> set[datetime]:
        """The publish times reserved at or after `since`, for the tops and for the videos, which share their slots."""
        return taken_slots(self._connection, since)

    def start_upload(self, top_id: int, publish_at: datetime, session_uri: str) -> None:
        self._update_top(top_id, "uploaded_at IS NULL", "publish_at = %s, upload_session_uri = %s", publish_at,
                         session_uri)

    def reset_upload(self, top_id: int) -> None:
        """Forget an upload session that YouTube never finished, and free its slot."""
        self._update_top(top_id, "uploaded_at IS NULL", "publish_at = NULL, upload_session_uri = NULL")

    def set_youtube_video(self, top_id: int, youtube_id: str) -> None:
        """Record that YouTube has the top, so it can't change any more and the next one can be picked."""
        self._update_top(top_id, "uploaded_at IS NULL",
                         "youtube_video_id = %s, upload_session_uri = NULL, uploaded_at = now()", youtube_id)

    def mark_thumbnail_set(self, top_id: int) -> None:
        self._update_top(top_id, "uploaded_at IS NOT NULL", "thumbnail_set = true")

    def skip_thumbnail(self, top_id: int, warning: str) -> None:
        """Record that the top goes out without its thumbnail, which YouTube refused, and why."""
        self._update_top(top_id, "uploaded_at IS NOT NULL", "thumbnail_set = true, warning = %s", warning)

    def forget_metadata(self, top_id: int) -> None:
        """Forget the title, description and thumbnail, so the metadata job makes them again."""
        self._update_top(top_id, "uploaded_at IS NULL", "title = NULL, description = NULL, thumbnail = NULL")

    def processing_uploads(self) -> list[ProcessingTop]:
        """The tops YouTube has with their thumbnail and hasn't finished processing, oldest first."""
        rows = self._connection.execute(
            "SELECT id, number, youtube_video_id FROM tops "
            "WHERE thumbnail_set AND processed_at IS NULL AND error IS NULL ORDER BY id").fetchall()
        return [ProcessingTop(*row) for row in rows]

    def mark_uploaded(self, top_id: int) -> None:
        """Record that YouTube processed the top, so its files aren't needed any more."""
        self._update_top(top_id, "uploaded_at IS NOT NULL AND error IS NULL", "processed_at = now()")

    def mark_upload_failed(self, top_id: int, error: str) -> None:
        """Record that YouTube lost the top or couldn't process it, and why, and free its publish slot. Its goals
        and its number stay used."""
        self._update_top(top_id, "uploaded_at IS NOT NULL AND processed_at IS NULL", "error = %s, publish_at = NULL",
                         error)

    # --- The cleaner ---

    @contextmanager
    def claim_finished(self) -> Iterator[FinishedTop | None]:
        """Lock the next top whose files can go for the duration of the block, or yield None if there is none."""
        with self._connection.transaction():
            row = self._connection.execute(
                """
                SELECT id, number, error IS NOT NULL, video, thumbnail FROM tops
                WHERE (processed_at IS NOT NULL OR error IS NOT NULL) AND cleaned_at IS NULL
                ORDER BY id LIMIT 1
                FOR UPDATE SKIP LOCKED
                """).fetchone()
            if row is None:
                yield None
                return
            top_id, number, failed, video, thumbnail = row
            files = tuple(name for clip in self.clips(top_id).values() for name in (clip.video, clip.boost) if name)
            yield FinishedTop(top_id, number, failed, files, video, thumbnail)

    def mark_cleaned(self, top_id: int) -> None:
        self._update_top(top_id, "cleaned_at IS NULL", "cleaned_at = now()")

    # --- The orchestrator ---

    def upload_errors(self, top_ids: Iterable[int]) -> dict[int, tuple[int, str]]:
        """Of the tops given, those YouTube lost or could not process: their number and why, by ID."""
        rows = self._connection.execute(
            "SELECT id, number, error FROM tops WHERE id = ANY(%s) AND error IS NOT NULL ORDER BY id",
            (list(top_ids),)).fetchall()
        return {top_id: (number, error) for top_id, number, error in rows}

    def warning_of(self, top_id: int) -> str | None:
        """Why the top went out without its thumbnail, if it did."""
        row = self._connection.execute("SELECT warning FROM tops WHERE id = %s", (top_id,)).fetchone()
        return row[0] if row else None

    def top_counts(self) -> TopCounts:
        processing, uploaded, failed = self._connection.execute(
            """
            SELECT count(*) FILTER (WHERE processed_at IS NULL AND error IS NULL), count(processed_at), count(error)
            FROM tops WHERE thumbnail_set OR error IS NOT NULL
            """).fetchone()
        return TopCounts(self.count_usable_goals(), processing, uploaded, failed)

    def _update_top(self, top_id: int, state: str, changes: str, *params) -> None:
        """Raises LookupError unless the top is in `state`, a condition on its columns."""
        updated = self._connection.execute(f"UPDATE tops SET {changes} WHERE id = %s AND {state}",
                                           (*params, top_id)).rowcount
        if updated != 1:
            raise LookupError(f"Top {top_id} does not exist, or its upload is not at that point.")

    def _usable_goals(self, listed: Sequence[Player]) -> list[TopGoal]:
        rows = self._connection.execute(f"SELECT {GOAL_COLUMNS} {USABLE_GOALS}").fetchall()
        goals = [_to_goal(None, None, 0, *row) for row in rows]
        return [replace(goal, popularity=popularity_of(goal.event, goal.recorded, listed)) for goal in goals]

    def _goals_of(self, top_id: int) -> list[TopGoal]:
        """The top's goals that weren't dropped."""
        rows = self._connection.execute(
            f"""
            SELECT top_goals.popularity, top_goals.start_seconds, top_goals.render_attempts, {GOAL_COLUMNS}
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


def _to_goal(popularity: int | None, start_seconds: float | None, render_attempts: int, match_id: int,
             ballchasing_id: UUID, download_url: str, played_at: datetime, players: list[dict] | None, recorded: dict | None,
             *event) -> TopGoal:
    return TopGoal(to_event(*event), match_id, ballchasing_id, download_url, played_at, popularity,
                   tuple(MatchPlayer.from_dict(player) for player in players or ()),
                   Player.from_dict(recorded) if recorded else None, start_seconds, render_attempts)
