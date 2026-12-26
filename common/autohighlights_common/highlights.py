"""The goals of each rendered match, which the renderer gets from the game, and the shorts made of them, as the
`replay_events`, `shorts` and `short_plays` tables, and the goal capture columns of `matches`, store them."""

import math
import secrets
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from autohighlights_common.database import Database
from autohighlights_common.matches import Account, JsonbEntry, MatchPlayer, MatchStatus, Player
from autohighlights_common.videos import VideoStatus

if TYPE_CHECKING:
    # Only for its type: the jobs that use the repository without settings, such as the cleaner, have no pydantic.
    from autohighlights_common.settings import ShortsSettings

# The columns `to_event` reads.
EVENT_COLUMNS = ("replay_events.id, replay_events.event_type, replay_events.event_order, replay_events.frame, "
                 "replay_events.scorer_name, replay_events.scorer_team, replay_events.scorer_match, "
                 "replay_events.scorer, replay_events.by_recorded_player, replay_events.time_status, "
                 "replay_events.seconds_to_end, replay_events.time_reason, replay_events.shot_surface, "
                 "replay_events.shot_height, replay_events.shot_resets, replay_events.points, "
                 "replay_events.score_problem")
# The columns `_to_short` reads.
SHORT_COLUMNS = ("id, match_id, short_key, state, settings, layout, skip_reason, attempts, failed_stage, error, "
                 "video_path, width, height, fps, duration_seconds, size_bytes, metadata")
# The columns of a ShortProgress, in its order.
PROGRESS_COLUMNS = "id, short_key, state, skip_reason, failed_stage, error"
# A short's video in one of these still goes through the editor, now or once it is repaired or resumed.
BEFORE_THE_EDIT = (VideoStatus.ASSEMBLING, VideoStatus.INCOMPLETE, VideoStatus.WAITING_FOR_USER)


class ScorerMatch(StrEnum):
    """How a goal's scorer, as the replay lists them by name and team, was found among the replay's players."""

    RESOLVED = "resolved"
    # Several players of the scorer's team have that name.
    AMBIGUOUS = "ambiguous"
    NOT_FOUND = "not_found"
    # The goal's team has more goals listed than it scored, as an own goal may be: which of them is the own goal can't
    # be told, so none is credited.
    UNCERTAIN_TEAM = "uncertain_team"


class FrameTimeStatus(StrEnum):
    """Whether a replay frame, such as a goal's, could be timed on the video."""

    OK = "ok"
    # Not in the video: shown before the recording started or after it stopped, or never shown.
    OUTSIDE_SPAN = "outside_span"
    # In the video, but when exactly can't be told.
    UNAVAILABLE = "unavailable"


class ShotSurface(StrEnum):
    """What the scorer's car was on when they hit the ball."""

    GROUND = "ground"
    WALL = "wall"
    AIR = "air"


class EventType(StrEnum):
    GOAL = "goal"


class CaptureState(StrEnum):
    """What a match's current render gives the shorts."""

    # Its goals can be trusted: none means the match had none.
    COMPLETE = "complete"
    # Its goals can't be trusted, so it gives no plays.
    PROBLEM = "problem"
    # It isn't rendered, or it was rendered before the renderer captured goals: it gives no plays, without failing.
    UNAVAILABLE = "unavailable"


class ShortState(StrEnum):
    PENDING_RENDER = "pending_render"
    RENDERED = "rendered"
    # Its package is ready: to be uploaded to YouTube, and for you to post on the other platforms.
    READY = "ready"
    # YouTube has it, and is processing it. Its package stays.
    PROCESSING = "processing"
    # YouTube processed it. It goes public at its slot.
    UPLOADED = "uploaded"
    FAILED = "failed"
    # The match gives no short: see SkipReason.
    SKIPPED = "skipped"


class ShortQueue(StrEnum):
    """What a short waits for."""

    # The metadata job: it is rendered, whatever became of its match's video.
    PACKAGE = "package"
    # The uploader: its package is ready, and YouTube has its match's video, or never will: the video failed, or the
    # match is in none.
    UPLOAD = "upload"


# The shorts in each queue.
SHORTS_WAITING = {
    ShortQueue.PACKAGE: f"shorts.state = '{ShortState.RENDERED}'",
    ShortQueue.UPLOAD: f"""
        shorts.state = '{ShortState.READY}' AND NOT EXISTS (
            SELECT 1 FROM matches JOIN videos ON videos.id = matches.video_id
            WHERE matches.id = shorts.match_id AND NOT videos.thumbnail_set
              AND videos.status NOT IN ('{VideoStatus.UPLOADED}', '{VideoStatus.CLEANED}', '{VideoStatus.FAILED}'))
    """,
}
# Those whose upload already started come first, then the oldest.
SHORT_ORDER = "shorts.upload_session_uri IS NULL, shorts.id"


class SkipReason(StrEnum):
    # The video's player has no goal with a trustworthy time in the match.
    NO_ELIGIBLE_GOALS = "no_eligible_goals"
    # Their goals don't fill min_seconds, even with longer build-ups.
    UNDER_MIN_LENGTH = "under_min_length"
    # The match's goal capture isn't complete.
    NO_TRUSTWORTHY_GOALS = "no_trustworthy_goals"


class ShortStage(StrEnum):
    """Where a short failed."""

    RENDER = "render"
    METADATA = "metadata"
    UPLOAD = "upload"


class ShortLayout(StrEnum):
    # The uncropped gameplay, sharp, over a blurred copy of itself.
    BLURRED_BACKGROUND = "blurred_background"


@dataclass(frozen=True)
class ReplayPlayer(JsonbEntry):
    """A player of the loaded replay, as the AutoHighlights plugin reports them. `key` is the replay's own ID for them,
    `uid` their SteamID and `epic_id` their Epic account ID, each empty when they have none."""

    key: str
    name: str
    team: str
    platform: str
    uid: str
    epic_id: str

    @classmethod
    def from_status(cls, data: dict) -> Self:
        return cls(**{each.name: data[each.name] for each in fields(cls)})

    def has_account(self, account: Account) -> bool:
        """Whether this is the account ballchasing names as `account`: Steam players by their SteamID, Epic players by
        their Epic account ID, in any case."""
        platform, platform_id = account
        if not platform or not platform_id:
            return False
        return self.platform == platform and platform_id.lower() in (self.uid.lower(), self.epic_id.lower())

    def describe(self) -> str:
        return f"{self.name} ({self.key}, {self.team})"


@dataclass(frozen=True)
class GoalScore:
    """How a goal was scored, by the scorer's last touch before it, and its points for the "Top 20 goals" videos: what
    their car was on, how high its center was, in Unreal units, and how many flip resets they had got in that flight."""

    surface: ShotSurface
    height: float
    resets: int
    points: int

    def __post_init__(self) -> None:
        if not math.isfinite(self.height) or self.resets < 0 or self.points < 1:
            raise ValueError(f"Not a goal's score: {self}.")


@dataclass(frozen=True)
class ReplayEvent:
    """A goal of a render, numbered from 1 in the order they were scored. The scorer is the name and team the replay
    lists, how they were found among its players, and the player when found. `seconds_to_end` is when it shows in the
    render, counted back from its end, only when `time_status` is OK, and `time_reason` says why it isn't. `score` is how
    it was scored, or `score_problem` why that can't be told. A goal saved before goals were scored has neither. `id` is
    its row's, once saved."""

    order: int
    frame: int
    scorer_name: str
    scorer_team: str
    scorer_match: ScorerMatch
    scorer: ReplayPlayer | None
    by_recorded_player: bool
    time_status: FrameTimeStatus
    seconds_to_end: float | None = None
    time_reason: str | None = None
    score: GoalScore | None = None
    score_problem: str | None = None
    event_type: EventType = EventType.GOAL
    id: int | None = None


@dataclass(frozen=True)
class GoalCapture:
    """What the renderer got of a render's goals: the render attempt's `token`, which marks the render's generation,
    the version of its events file, and its goals, or the problem that makes them untrustworthy."""

    token: str
    events_version: int
    events: tuple[ReplayEvent, ...] = ()
    problem: str | None = None

    def __post_init__(self) -> None:
        if self.problem is not None and self.events:
            raise ValueError("A goal capture with a problem has no goals.")


@dataclass(frozen=True)
class MatchGoals:
    """What a match gives the shorts: its capture state and, when complete, the goals of its current render in the
    order they were scored, each with its row's ID. `problem` says why its goals can't be trusted."""

    match_id: int
    state: CaptureState
    goals: tuple[ReplayEvent, ...] = ()
    problem: str | None = None


@dataclass(frozen=True)
class ShortPlay:
    """A play of a short: one goal of the short's match, cut from that match's render. The seconds are counted from the
    start of the render."""

    event_id: int
    start_seconds: float
    goal_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class ShortPick:
    """What was picked for a match's short: its plays, in the order they play, and their layout, or why it gives no
    short."""

    plays: tuple[ShortPlay, ...] = ()
    layout: ShortLayout | None = None
    skip_reason: SkipReason | None = None

    def __post_init__(self) -> None:
        made = bool(self.plays) and self.layout is not None and self.skip_reason is None
        skipped = not self.plays and self.layout is None and self.skip_reason is not None
        if not (made or skipped):
            raise ValueError("A pick has plays and a layout, or only the reason it gives no short.")


@dataclass(frozen=True)
class ShortMedia:
    """A short's file, as measured once it is made: its size in pixels, frame rate, length and size in bytes."""

    width: int
    height: int
    fps: float
    duration_seconds: float
    size_bytes: int


@dataclass(frozen=True)
class Short:
    """A match's short. `key` names its folders. `settings` are the [shorts] settings it was picked with, as JSON:
    settings.toml may have changed since. Once rendered, `video_path` is its file, relative to folders.shorts, and
    `media` what was measured on it. `metadata` is its text for each platform, once written, as the metadata job's
    document."""

    id: int
    match_id: int
    key: str
    state: ShortState
    settings: dict[str, Any]
    layout: ShortLayout | None
    skip_reason: SkipReason | None
    plays: tuple[ShortPlay, ...]
    attempts: int = 0
    failed_stage: ShortStage | None = None
    error: str | None = None
    video_path: str | None = None
    media: ShortMedia | None = None
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True)
class ShortProgress:
    """What the jobs have written about a short."""

    id: int
    key: str
    state: ShortState
    skip_reason: SkipReason | None = None
    failed_stage: ShortStage | None = None
    error: str | None = None


@dataclass(frozen=True)
class ShortCounts:
    """How many shorts are in each state. `pending` wait for the editor, `rendered` for their package, `ready` for their
    upload, and `processing` for YouTube to process them. `blocked` wait for the editor too, but their match's video no
    longer goes through it, so nothing makes them. `skipped` and `failed` hold only the reasons and stages that have
    any."""

    pending: int = 0
    blocked: int = 0
    rendered: int = 0
    ready: int = 0
    processing: int = 0
    uploaded: int = 0
    skipped: dict[SkipReason, int] = field(default_factory=dict)
    failed: dict[ShortStage, int] = field(default_factory=dict)


@dataclass(frozen=True)
class PackagedShort:
    """A short with a package, on YouTube or not: its key, its YouTube title, and its folder, relative to
    folders.shorts."""

    key: str
    title: str
    package_path: str


@dataclass(frozen=True)
class PendingShortUpload:
    """A short to upload to YouTube, with its text there and its file, relative to folders.shorts. `publish_at` and
    `session_uri` are set once an upload session starts."""

    id: int
    key: str
    title: str
    description: str
    video_path: str
    publish_at: datetime | None = None
    session_uri: str | None = None

    @property
    def label(self) -> str:
        """What the logs call it."""
        return f"short {self.key}"


@dataclass(frozen=True)
class ProcessingShort:
    """A short that YouTube has, waiting for YouTube to finish processing it."""

    id: int
    key: str
    youtube_id: str

    @property
    def label(self) -> str:
        return f"short {self.key}"


@dataclass(frozen=True)
class SourcePlay:
    """A play of a short and where it comes from: its goal's number in the match and replay frame."""

    play: ShortPlay
    goal_order: int
    replay_frame: int


@dataclass(frozen=True)
class ShortSources:
    """Where a short comes from: its match's ballchasing ID, playlist (None only for a match saved before 2026-12-16)
    and players, as the game showed them, its plays in the order they play, and the video the match is in now with the
    player it is about, or None for both if it is in none."""

    ballchasing_id: UUID
    playlist: str | None
    players: tuple[MatchPlayer, ...]
    plays: tuple[SourcePlay, ...]
    video_id: int | None
    player: Player | None


def save_capture(connection: psycopg.Connection, match_id: int, capture: GoalCapture) -> str | None:
    """Save `capture` as what the match's current render gives the shorts, in the transaction that marks the match
    rendered. The goals of its earlier renders stay, under their own token.

    The goals are saved in a savepoint: if the DB refuses them, none is saved, and the capture is saved with the problem
    that says why, so the render goes on. Returns the capture's problem as saved, or None if its goals are saved."""
    problem = capture.problem
    if problem is None and capture.events:
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO replay_events (match_id, render_token, event_type, event_order, frame, scorer_name,
                                               scorer_team, scorer_match, scorer, by_recorded_player, time_status,
                                               seconds_to_end, time_reason, shot_surface, shot_height,
                                               shot_resets, points, score_problem)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (match_id, render_token, event_type, event_order) DO NOTHING
                    """,
                    [(match_id, capture.token, event.event_type.value, event.order, event.frame, event.scorer_name,
                      event.scorer_team, event.scorer_match.value,
                      Jsonb(event.scorer.to_dict()) if event.scorer else None, event.by_recorded_player,
                      event.time_status.value, event.seconds_to_end, event.time_reason, *_score_values(event.score),
                      event.score_problem)
                     for event in capture.events],
                )
        except (psycopg.IntegrityError, psycopg.DataError) as error:
            problem = f"Saving the goals failed: {error.diag.message_primary or error}"
    updated = connection.execute(
        "UPDATE matches SET render_token = %s, events_version = %s, goal_capture_problem = %s WHERE id = %s",
        (capture.token, capture.events_version, problem, match_id),
    ).rowcount
    if updated != 1:
        raise LookupError(f"Match {match_id} does not exist.")
    return problem


class HighlightRepository(Database):
    """The goals of the rendered matches, and the shorts made of them."""

    def match_goals(self, match_id: int) -> MatchGoals:
        """What the match gives the shorts. Raises LookupError if it doesn't exist."""
        rows = self._connection.execute(
            f"""
            SELECT matches.status, matches.render_token, matches.goal_capture_problem, {EVENT_COLUMNS}
            FROM matches
            LEFT JOIN replay_events ON replay_events.match_id = matches.id
                                   AND replay_events.render_token = matches.render_token
            WHERE matches.id = %s
            ORDER BY replay_events.event_type, replay_events.event_order
            """,
            (match_id,),
        ).fetchall()
        if not rows:
            raise LookupError(f"Match {match_id} does not exist.")
        status, token, problem = rows[0][:3]
        goals = [to_event(event_id, *event) for _, _, _, event_id, *event in rows if event_id is not None]
        return _to_match_goals(match_id, status, token, problem, goals)

    def save_pick(self, match_id: int, pick: ShortPick, settings: "ShortsSettings") -> Short:
        """Save what was picked for the match's short, picked with `settings`, unless the match has a short already: a
        pick is saved once, so a retry never chooses another one. Returns the match's short as saved.

        Raises LookupError if the match doesn't exist or is in no video."""
        with self._connection.transaction():
            row = self._connection.execute("SELECT video_id FROM matches WHERE id = %s", (match_id,)).fetchone()
            if row is None or row[0] is None:
                raise LookupError(f"Match {match_id} does not exist or is in no video.")
            state = ShortState.SKIPPED if pick.skip_reason else ShortState.PENDING_RENDER
            row = self._connection.execute(
                """
                INSERT INTO shorts (match_id, short_key, layout, settings, state, skip_reason)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (match_id) DO NOTHING
                RETURNING id
                """,
                (match_id, short_key(row[0], match_id), pick.layout, Jsonb(settings.model_dump(mode="json")),
                 state.value, pick.skip_reason),
            ).fetchone()
            if row and pick.plays:
                with self._connection.cursor() as cursor:
                    cursor.executemany(
                        """
                        INSERT INTO short_plays (short_id, play_order, match_id, event_id, start_seconds, goal_seconds,
                                                 end_seconds)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        [(row[0], order, match_id, play.event_id, play.start_seconds, play.goal_seconds,
                          play.end_seconds) for order, play in enumerate(pick.plays, start=1)],
                    )
        return self.short_of(match_id)

    def short_of(self, match_id: int) -> Short | None:
        """The match's short, or None if nothing was picked for it yet."""
        row = self._connection.execute(f"SELECT {SHORT_COLUMNS} FROM shorts WHERE match_id = %s",
                                       (match_id,)).fetchone()
        return self._to_short(row) if row else None

    @contextmanager
    def claim_next_short(self, state: ShortState, short_id: int | None = None,
                         skip: Collection[int] = ()) -> Iterator[Short | None]:
        """Lock the oldest short in `state`, or the short `short_id` if it is in `state`, for the duration of the block,
        or yield None if there is none. The shorts whose IDs are in `skip`, and those locked by another job, are
        skipped. Changes made in the block are committed when it exits normally and rolled back if it raises."""
        with self._connection.transaction():
            row = self._connection.execute(
                f"""
                SELECT {SHORT_COLUMNS} FROM shorts
                WHERE state = %s AND id <> ALL(%s::bigint[]) AND (%s::bigint IS NULL OR id = %s)
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
                """,
                (state.value, list(skip), short_id, short_id),
            ).fetchone()
            yield self._to_short(row) if row else None

    # --- The orchestrator and its page ---

    def next_short(self, queue: ShortQueue, skip: Collection[int] = ()) -> ShortProgress | None:
        """The short the job of `queue` takes next, but for those whose IDs are in `skip`, without locking it."""
        row = self._next(PROGRESS_COLUMNS, queue, skip)
        return _to_short_progress(row) if row else None

    def count_shorts(self, queue: ShortQueue, skip: Collection[int] = ()) -> int:
        """How many shorts are in `queue`, locked or not, but for those whose IDs are in `skip`."""
        return self._connection.execute(
            f"SELECT count(*) FROM shorts WHERE {SHORTS_WAITING[queue]} AND id <> ALL(%s::bigint[])", (list(skip),),
        ).fetchone()[0]

    def short_progress(self, short_id: int) -> ShortProgress:
        """Raises LookupError if the short doesn't exist."""
        row = self._connection.execute(f"SELECT {PROGRESS_COLUMNS} FROM shorts WHERE id = %s", (short_id,)).fetchone()
        if row is None:
            raise LookupError(f"Short {short_id} does not exist.")
        return _to_short_progress(row)

    def last_short_id(self) -> int:
        """The ID of the last short picked, or 0 if there is none."""
        return self._connection.execute("SELECT coalesce(max(id), 0) FROM shorts").fetchone()[0]

    def shorts_after(self, short_id: int, also: Collection[int] = ()) -> list[ShortProgress]:
        """The shorts picked after the short `short_id`, and those whose IDs are in `also`, oldest first."""
        rows = self._connection.execute(
            f"SELECT {PROGRESS_COLUMNS} FROM shorts WHERE id > %s OR id = ANY(%s::bigint[]) ORDER BY id",
            (short_id, list(also)),
        ).fetchall()
        return [_to_short_progress(row) for row in rows]

    def short_counts(self) -> ShortCounts:
        """How many of all the shorts are in each state."""
        blocked, pending, *counts = self._connection.execute(
            """
            SELECT count(*) FILTER (WHERE state = 'pending_render' AND NOT coalesce(videos.status = ANY(%s), false)),
                   count(*) FILTER (WHERE state = 'pending_render'),
                   count(*) FILTER (WHERE state = 'rendered'),
                   count(*) FILTER (WHERE state = 'ready'),
                   count(*) FILTER (WHERE state = 'processing'),
                   count(*) FILTER (WHERE state = 'uploaded')
            FROM shorts
            JOIN matches ON matches.id = shorts.match_id
            LEFT JOIN videos ON videos.id = matches.video_id
            """,
            ([status.value for status in BEFORE_THE_EDIT],),
        ).fetchone()
        reasons = self._connection.execute(
            "SELECT skip_reason, count(*) FROM shorts WHERE state = 'skipped' GROUP BY skip_reason",
        ).fetchall()
        stages = self._connection.execute(
            "SELECT failed_stage, count(*) FROM shorts WHERE state = 'failed' GROUP BY failed_stage",
        ).fetchall()
        return ShortCounts(pending - blocked, blocked, *counts,
                           {SkipReason(reason): count for reason, count in reasons},
                           {ShortStage(stage): count for stage, count in stages})

    def packaged_shorts(self, limit: int) -> list[PackagedShort]:
        """The last `limit` shorts that got their package, on YouTube or not, newest first."""
        rows = self._connection.execute(
            """
            SELECT short_key, metadata #>> '{youtube,title}', package_path
            FROM shorts WHERE package_path IS NOT NULL ORDER BY id DESC LIMIT %s
            """,
            (limit,),
        ).fetchall()
        return [PackagedShort(*row) for row in rows]

    # --- What the jobs read and write about one short ---

    def short_sources(self, short_id: int) -> ShortSources:
        """Where the short comes from, whatever became of its match's video since. Raises LookupError if the short
        doesn't exist."""
        row = self._connection.execute(
            """
            SELECT matches.ballchasing_id, matches.playlist, matches.replay_players, videos.id, videos.player
            FROM shorts
            JOIN matches ON matches.id = shorts.match_id
            LEFT JOIN videos ON videos.id = matches.video_id
            WHERE shorts.id = %s
            """,
            (short_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Short {short_id} does not exist.")
        ballchasing_id, playlist, players, video_id, player = row
        plays = self._connection.execute(
            """
            SELECT short_plays.event_id, short_plays.start_seconds, short_plays.goal_seconds, short_plays.end_seconds,
                   replay_events.event_order, replay_events.frame
            FROM short_plays
            JOIN replay_events ON replay_events.id = short_plays.event_id
            WHERE short_plays.short_id = %s
            ORDER BY short_plays.play_order
            """,
            (short_id,),
        ).fetchall()
        return ShortSources(
            ballchasing_id,
            playlist,
            tuple(MatchPlayer.from_dict(entry) for entry in players or ()),
            tuple(SourcePlay(ShortPlay(*play), goal_order, frame) for *play, goal_order, frame in plays),
            video_id,
            Player.from_dict(player) if player else None,
        )

    def short_titles(self) -> set[str]:
        """The YouTube titles given to the shorts so far, which the shorts' titles don't repeat while they can."""
        rows = self._connection.execute(
            "SELECT metadata #>> '{youtube,title}' FROM shorts WHERE metadata #>> '{youtube,title}' IS NOT NULL",
        ).fetchall()
        return {title for (title,) in rows}

    def rendered_again(self, short_id: int) -> bool:
        """Whether the short's match was rendered again since its plays were picked: their times are then those of an
        earlier recording."""
        return self._connection.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM short_plays
                JOIN replay_events ON replay_events.id = short_plays.event_id
                JOIN matches ON matches.id = short_plays.match_id
                WHERE short_plays.short_id = %s AND matches.render_token IS DISTINCT FROM replay_events.render_token
            )
            """,
            (short_id,),
        ).fetchone()[0]

    def mark_short_rendered(self, short_id: int, video_path: str, media: ShortMedia) -> None:
        """Record the short's file, made and checked, at `video_path` relative to folders.shorts, and count the try
        that made it. Raises LookupError unless the short waits to be rendered."""
        self._update_unrendered(
            short_id,
            "state = %s, video_path = %s, width = %s, height = %s, fps = %s, duration_seconds = %s, size_bytes = %s, "
            "attempts = attempts + 1, error = NULL",
            ShortState.RENDERED.value, video_path, media.width, media.height, media.fps, media.duration_seconds,
            media.size_bytes,
        )

    def mark_render_failed(self, short_id: int, error: str) -> None:
        """Record that the short's try failed and it can't be rendered, and why. Raises LookupError unless it waits to
        be rendered."""
        self._update_unrendered(short_id, "state = %s, failed_stage = %s, error = %s, attempts = attempts + 1",
                                ShortState.FAILED.value, ShortStage.RENDER.value, error)

    def record_render_retry(self, short_id: int, error: str) -> None:
        """Count a try that hit a temporary error, and keep the error: the short still waits to be rendered. Raises
        LookupError unless it does."""
        self._update_unrendered(short_id, "attempts = attempts + 1, error = %s", error)

    def save_short_metadata(self, short_id: int, metadata: dict[str, Any], version: int) -> None:
        """Save the rendered short's text, the metadata job's document of format `version`, once: a retry gives the
        same text. Raises LookupError unless the short is rendered without text yet."""
        self._update_short(short_id, [ShortState.RENDERED], "does not wait for its text",
                           "metadata = %s, metadata_version = %s", Jsonb(metadata), version,
                           condition="metadata IS NULL")

    def mark_short_ready(self, short_id: int, package_path: str, video_path: str) -> None:
        """Record the short's package, complete at `package_path`, with its file at `video_path`, both relative to
        folders.shorts. Raises LookupError unless the short is rendered with its text saved."""
        self._update_short(short_id, [ShortState.RENDERED], "does not wait for its package",
                           "state = %s, package_path = %s, video_path = %s", ShortState.READY.value, package_path,
                           video_path, condition="metadata IS NOT NULL")

    def mark_metadata_failed(self, short_id: int, error: str) -> None:
        """Record that the rendered short can't get its text or package, and why. Raises LookupError unless it is
        rendered."""
        self._update_short(short_id, [ShortState.RENDERED], "is not rendered",
                           "state = %s, failed_stage = %s, error = %s", ShortState.FAILED.value,
                           ShortStage.METADATA.value, error)

    # --- The uploader, as MatchRepository does with the videos ---

    def next_upload(self, skip: Collection[int] = ()) -> PendingShortUpload | None:
        """The next short to upload, but for those whose IDs are in `skip`."""
        row = self._next("id, short_key, metadata #>> '{youtube,title}', metadata #>> '{youtube,description}', "
                         "video_path, publish_at, upload_session_uri", ShortQueue.UPLOAD, skip)
        return PendingShortUpload(*row) if row else None

    def taken_slots(self, since: datetime) -> set[datetime]:
        """The shorts' publish times reserved at or after `since`."""
        rows = self._connection.execute("SELECT publish_at FROM shorts WHERE publish_at >= %s", (since,)).fetchall()
        return {publish_at for (publish_at,) in rows}

    def start_upload(self, short_id: int, publish_at: datetime, session_uri: str) -> None:
        self._update_unuploaded(short_id, "publish_at = %s, upload_session_uri = %s", publish_at, session_uri)

    def reset_upload(self, short_id: int) -> None:
        """Forget an upload session that YouTube never finished, and free its slot."""
        self._update_unuploaded(short_id, "publish_at = NULL, upload_session_uri = NULL")

    def set_youtube_video(self, short_id: int, youtube_id: str) -> None:
        """Record that YouTube has the short, so it only waits for YouTube's processing."""
        self._update_unuploaded(short_id, "state = %s, youtube_video_id = %s, upload_session_uri = NULL, "
                                "uploaded_at = now()", ShortState.PROCESSING.value, youtube_id)

    def processing_uploads(self) -> list[ProcessingShort]:
        """The shorts YouTube is processing, oldest first."""
        rows = self._connection.execute(
            "SELECT id, short_key, youtube_video_id FROM shorts WHERE state = %s ORDER BY id",
            (ShortState.PROCESSING.value,),
        ).fetchall()
        return [ProcessingShort(*row) for row in rows]

    def mark_uploaded(self, short_id: int) -> None:
        """Record that YouTube processed the short."""
        self._update_short(short_id, [ShortState.PROCESSING], "is not being processed by YouTube", "state = %s",
                           ShortState.UPLOADED.value)

    def mark_upload_failed(self, short_id: int, error: str) -> None:
        """Record that the short can't be uploaded, or that YouTube couldn't process it, and why, and free its publish
        slot. Its package stays."""
        self._update_short(short_id, [ShortState.READY, ShortState.PROCESSING], "is not being uploaded",
                           "state = %s, failed_stage = %s, error = %s, publish_at = NULL, upload_session_uri = NULL",
                           ShortState.FAILED.value, ShortStage.UPLOAD.value, error)

    def _next(self, columns: str, queue: ShortQueue, skip: Collection[int]) -> tuple | None:
        return self._connection.execute(
            f"SELECT {columns} FROM shorts WHERE {SHORTS_WAITING[queue]} AND id <> ALL(%s::bigint[]) "
            f"ORDER BY {SHORT_ORDER} LIMIT 1",
            (list(skip),),
        ).fetchone()

    def _update_unuploaded(self, short_id: int, changes: str, *params) -> None:
        self._update_short(short_id, [ShortState.READY], "does not wait for its upload", changes, *params)

    def _update_unrendered(self, short_id: int, changes: str, *params) -> None:
        self._update_short(short_id, [ShortState.PENDING_RENDER], "does not wait to be rendered", changes, *params)

    def _update_short(self, short_id: int, states: Collection[ShortState], otherwise: str, changes: str, *params,
                      condition: str = "TRUE") -> None:
        """Make `changes` to the short if it is in one of `states` and meets the SQL `condition`. Raises LookupError,
        saying that it does not exist or `otherwise`, if it isn't."""
        updated = self._connection.execute(
            f"UPDATE shorts SET {changes} WHERE id = %s AND state = ANY(%s) AND {condition}",
            (*params, short_id, [state.value for state in states]),
        ).rowcount
        if updated != 1:
            raise LookupError(f"Short {short_id} does not exist or {otherwise}.")

    def _to_short(self, row: tuple) -> Short:
        (short_id, match_id, key, state, settings, layout, skip_reason, attempts, failed_stage, error, video_path,
         *media, metadata) = row
        plays = self._connection.execute(
            """
            SELECT event_id, start_seconds, goal_seconds, end_seconds
            FROM short_plays
            WHERE short_id = %s
            ORDER BY play_order
            """,
            (short_id,),
        ).fetchall()
        return Short(
            id=short_id,
            match_id=match_id,
            key=key,
            state=ShortState(state),
            settings=settings,
            layout=ShortLayout(layout) if layout else None,
            skip_reason=SkipReason(skip_reason) if skip_reason else None,
            plays=tuple(ShortPlay(*play) for play in plays),
            attempts=attempts,
            failed_stage=ShortStage(failed_stage) if failed_stage else None,
            error=error,
            video_path=video_path,
            media=None if None in media else ShortMedia(*media),
            metadata=metadata,
        )


def short_key(video_id: int, match_id: int) -> str:
    """A new key for the short of a match of a video, which names its folders: the video's and the match's IDs, so you
    can tell which it is, and a random part, so it differs from the folders of a DB recreated since, whose IDs started
    over."""
    return f"v{video_id}-m{match_id}-{secrets.token_hex(4)}"


def _to_short_progress(row: tuple) -> ShortProgress:
    short_id, key, state, skip_reason, failed_stage, error = row
    return ShortProgress(short_id, key, ShortState(state), SkipReason(skip_reason) if skip_reason else None,
                         ShortStage(failed_stage) if failed_stage else None, error)


def _score_values(score: GoalScore | None) -> tuple:
    """A goal's shot_surface, shot_height, shot_resets and points."""
    return (score.surface.value, score.height, score.resets, score.points) if score else (None,) * 4


def to_event(event_id: int, event_type: str, order: int, frame: int, scorer_name: str, scorer_team: str,
             scorer_match: str, scorer: dict | None, by_recorded_player: bool, time_status: str,
             seconds_to_end: float | None, time_reason: str | None, shot_surface: str | None,
             shot_height: float | None, shot_resets: int | None, points: int | None,
             score_problem: str | None) -> ReplayEvent:
    """A goal, from its row's EVENT_COLUMNS."""
    score = GoalScore(ShotSurface(shot_surface), shot_height, shot_resets, points) if points is not None else None
    return ReplayEvent(order, frame, scorer_name, scorer_team, ScorerMatch(scorer_match),
                       ReplayPlayer.from_dict(scorer) if scorer else None, by_recorded_player,
                       FrameTimeStatus(time_status), seconds_to_end, time_reason, score, score_problem,
                       EventType(event_type), event_id)


def _to_match_goals(match_id: int, status: str, token: str | None, problem: str | None,
                    goals: Sequence[ReplayEvent]) -> MatchGoals:
    if status != MatchStatus.RENDERED or token is None:
        return MatchGoals(match_id, CaptureState.UNAVAILABLE)
    if problem is not None:
        return MatchGoals(match_id, CaptureState.PROBLEM, problem=problem)
    return MatchGoals(match_id, CaptureState.COMPLETE, tuple(goals))
