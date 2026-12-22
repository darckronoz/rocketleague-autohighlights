"""The goals of each rendered match, which the renderer gets from the game, and the shorts made of them, as the
`replay_events`, `shorts` and `short_plays` tables, and the goal capture columns of `matches`, store them."""

import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from autohighlights_common.database import Database
from autohighlights_common.matches import JsonbEntry, MatchPlayer, MatchStatus, Player

if TYPE_CHECKING:
    # Only for its type: the jobs that use the repository without settings, such as the cleaner, have no pydantic.
    from autohighlights_common.settings import ShortsSettings

# The columns `_to_event` reads.
EVENT_COLUMNS = ("replay_events.id, replay_events.event_type, replay_events.event_order, replay_events.frame, "
                 "replay_events.scorer_name, replay_events.scorer_team, replay_events.scorer_match, "
                 "replay_events.scorer, replay_events.by_recorded_player, replay_events.time_status, "
                 "replay_events.seconds_to_end, replay_events.time_reason")
# The columns `_to_short` reads.
SHORT_COLUMNS = ("id, video_id, short_key, state, settings, layout, skip_reason, attempts, failed_stage, error, "
                 "video_path, width, height, fps, duration_seconds, size_bytes, metadata")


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
    # Its package is ready to upload by hand.
    READY = "ready"
    FAILED = "failed"
    # The video gives no short: see SkipReason.
    SKIPPED = "skipped"


class SkipReason(StrEnum):
    # The video's player has no goal with a trustworthy time.
    NO_ELIGIBLE_GOALS = "no_eligible_goals"
    # Their goals don't fill min_seconds, even with longer build-ups.
    UNDER_MIN_LENGTH = "under_min_length"
    # No match of the video has a complete goal capture.
    NO_TRUSTWORTHY_GOALS = "no_trustworthy_goals"


class ShortStage(StrEnum):
    """Where a short failed."""

    RENDER = "render"
    METADATA = "metadata"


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
        return cls(**{field.name: data[field.name] for field in fields(cls)})

    def describe(self) -> str:
        return f"{self.name} ({self.key}, {self.team})"


@dataclass(frozen=True)
class ReplayEvent:
    """A goal of a render, numbered from 1 in the order they were scored. The scorer is the name and team the replay
    lists, how they were found among its players, and the player when found. `seconds_to_end` is when it shows in the
    render, counted back from its end, only when `time_status` is OK, and `time_reason` says why it isn't. `id` is its
    row's, once saved."""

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
    """A play of a short: one goal, cut from its match's render. The seconds are counted from the start of the
    render."""

    match_id: int
    event_id: int
    start_seconds: float
    goal_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class ShortPick:
    """What was picked for a video's short: its plays, in the order they play, and their layout, or why it gives no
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
    """A video's short. `key` names its folders. `settings` are the [shorts] settings it was picked with, as JSON:
    settings.toml may have changed since. Once rendered, `video_path` is its file, relative to folders.shorts, and
    `media` what was measured on it. `metadata` is its text for each platform, once written, as the metadata job's
    document."""

    id: int
    video_id: int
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
class SourcePlay:
    """A play of a short and where it comes from: its match's ballchasing ID and players, as the game showed them, and
    its goal's number in the match and replay frame."""

    play: ShortPlay
    ballchasing_id: UUID
    goal_order: int
    replay_frame: int
    players: tuple[MatchPlayer, ...]


@dataclass(frozen=True)
class ShortSources:
    """Where a short's plays come from, in the order they play, and the player its video is about."""

    player: Player
    plays: tuple[SourcePlay, ...]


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
                                               seconds_to_end, time_reason)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (match_id, render_token, event_type, event_order) DO NOTHING
                    """,
                    [(match_id, capture.token, event.event_type.value, event.order, event.frame, event.scorer_name,
                      event.scorer_team, event.scorer_match.value,
                      Jsonb(event.scorer.to_dict()) if event.scorer else None, event.by_recorded_player,
                      event.time_status.value, event.seconds_to_end, event.time_reason)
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

    def match_goals(self, match_ids: Sequence[int]) -> list[MatchGoals]:
        """What each match gives the shorts, in the order of `match_ids`. Raises LookupError if one doesn't exist."""
        rows = self._connection.execute(
            f"""
            SELECT matches.id, matches.status, matches.render_token, matches.goal_capture_problem, {EVENT_COLUMNS}
            FROM matches
            LEFT JOIN replay_events ON replay_events.match_id = matches.id
                                   AND replay_events.render_token = matches.render_token
            WHERE matches.id = ANY(%s)
            ORDER BY matches.id, replay_events.event_type, replay_events.event_order
            """,
            (list(match_ids),),
        ).fetchall()
        captures: dict[int, tuple] = {}
        goals: dict[int, list[ReplayEvent]] = {}
        for match_id, status, token, problem, event_id, *event in rows:
            captures[match_id] = (status, token, problem)
            if event_id is not None:
                goals.setdefault(match_id, []).append(_to_event(event_id, *event))
        if missing := [match_id for match_id in match_ids if match_id not in captures]:
            raise LookupError(f"Matches {missing} do not exist.")
        return [_to_match_goals(match_id, *captures[match_id], goals.get(match_id, ())) for match_id in match_ids]

    def save_pick(self, video_id: int, pick: ShortPick, settings: "ShortsSettings") -> Short:
        """Save what was picked for the video's short, picked with `settings`, unless the video has a short already: a
        pick is saved once, so a retry never chooses another one. Returns the video's short as saved.

        Raises LookupError if the video doesn't exist, or a play's match isn't one of the video's."""
        with self._connection.transaction():
            if self._connection.execute("SELECT 1 FROM videos WHERE id = %s", (video_id,)).fetchone() is None:
                raise LookupError(f"Video {video_id} does not exist.")
            ours = {match_id for (match_id,) in self._connection.execute(
                "SELECT id FROM matches WHERE video_id = %s", (video_id,)).fetchall()}
            if others := sorted({play.match_id for play in pick.plays} - ours):
                raise LookupError(f"Matches {others} are not in video {video_id}.")
            state = ShortState.SKIPPED if pick.skip_reason else ShortState.PENDING_RENDER
            row = self._connection.execute(
                """
                INSERT INTO shorts (video_id, short_key, layout, settings, state, skip_reason)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (video_id) DO NOTHING
                RETURNING id
                """,
                (video_id, short_key(video_id), pick.layout, Jsonb(settings.model_dump(mode="json")), state.value,
                 pick.skip_reason),
            ).fetchone()
            if row and pick.plays:
                with self._connection.cursor() as cursor:
                    cursor.executemany(
                        """
                        INSERT INTO short_plays (short_id, play_order, match_id, event_id, start_seconds, goal_seconds,
                                                 end_seconds)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        [(row[0], order, play.match_id, play.event_id, play.start_seconds, play.goal_seconds,
                          play.end_seconds) for order, play in enumerate(pick.plays, start=1)],
                    )
        return self.short_of(video_id)

    def short_of(self, video_id: int) -> Short | None:
        """The video's short, or None if nothing was picked for it yet."""
        row = self._connection.execute(f"SELECT {SHORT_COLUMNS} FROM shorts WHERE video_id = %s",
                                       (video_id,)).fetchone()
        return self._to_short(row) if row else None

    @contextmanager
    def claim_next_short(self, state: ShortState, short_id: int | None = None) -> Iterator[Short | None]:
        """Lock the oldest short in `state`, or the short `short_id` if it is in `state`, for the duration of the block,
        or yield None if there is none. Shorts locked by another job are skipped. Changes made in the block are
        committed when it exits normally and rolled back if it raises."""
        with self._connection.transaction():
            row = self._connection.execute(
                f"""
                SELECT {SHORT_COLUMNS} FROM shorts
                WHERE state = %s AND (%s::bigint IS NULL OR id = %s)
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
                """,
                (state.value, short_id, short_id),
            ).fetchone()
            yield self._to_short(row) if row else None

    def short_sources(self, short_id: int) -> ShortSources:
        """Where the short's plays come from, whatever became of its video and matches since. Raises LookupError if
        the short doesn't exist."""
        row = self._connection.execute(
            "SELECT videos.player FROM shorts JOIN videos ON videos.id = shorts.video_id WHERE shorts.id = %s",
            (short_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Short {short_id} does not exist.")
        plays = self._connection.execute(
            """
            SELECT short_plays.match_id, short_plays.event_id, short_plays.start_seconds, short_plays.goal_seconds,
                   short_plays.end_seconds, matches.ballchasing_id, replay_events.event_order, replay_events.frame,
                   matches.replay_players
            FROM short_plays
            JOIN matches ON matches.id = short_plays.match_id
            JOIN replay_events ON replay_events.id = short_plays.event_id
            WHERE short_plays.short_id = %s
            ORDER BY short_plays.play_order
            """,
            (short_id,),
        ).fetchall()
        return ShortSources(Player.from_dict(row[0]), tuple(
            SourcePlay(ShortPlay(*play), ballchasing_id, goal_order, frame,
                       tuple(MatchPlayer.from_dict(entry) for entry in players or ()))
            for *play, ballchasing_id, goal_order, frame, players in plays
        ))

    def short_titles(self) -> set[str]:
        """The YouTube titles given to the shorts so far, which the shorts' titles don't repeat while they can."""
        rows = self._connection.execute(
            "SELECT metadata #>> '{youtube,title}' FROM shorts WHERE metadata #>> '{youtube,title}' IS NOT NULL",
        ).fetchall()
        return {title for (title,) in rows}

    def rerendered_matches(self, short_id: int) -> list[int]:
        """The matches of the short's plays that were rendered again since the plays were picked: the times of their
        plays are those of an earlier recording."""
        rows = self._connection.execute(
            """
            SELECT DISTINCT short_plays.match_id
            FROM short_plays
            JOIN replay_events ON replay_events.id = short_plays.event_id
            JOIN matches ON matches.id = short_plays.match_id
            WHERE short_plays.short_id = %s AND matches.render_token IS DISTINCT FROM replay_events.render_token
            ORDER BY short_plays.match_id
            """,
            (short_id,),
        ).fetchall()
        return [match_id for (match_id,) in rows]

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
        self._update_short(short_id, ShortState.RENDERED, "does not wait for its text",
                           "metadata = %s, metadata_version = %s", Jsonb(metadata), version,
                           condition="metadata IS NULL")

    def mark_short_ready(self, short_id: int, package_path: str, video_path: str) -> None:
        """Record the short's package, complete at `package_path`, with its file at `video_path`, both relative to
        folders.shorts. Raises LookupError unless the short is rendered with its text saved."""
        self._update_short(short_id, ShortState.RENDERED, "does not wait for its package",
                           "state = %s, package_path = %s, video_path = %s", ShortState.READY.value, package_path,
                           video_path, condition="metadata IS NOT NULL")

    def mark_metadata_failed(self, short_id: int, error: str) -> None:
        """Record that the rendered short can't get its text or package, and why. Raises LookupError unless it is
        rendered."""
        self._update_short(short_id, ShortState.RENDERED, "is not rendered",
                           "state = %s, failed_stage = %s, error = %s", ShortState.FAILED.value,
                           ShortStage.METADATA.value, error)

    def _update_unrendered(self, short_id: int, changes: str, *params) -> None:
        self._update_short(short_id, ShortState.PENDING_RENDER, "does not wait to be rendered", changes, *params)

    def _update_short(self, short_id: int, state: ShortState, otherwise: str, changes: str, *params,
                      condition: str = "TRUE") -> None:
        """Make `changes` to the short if it is in `state` and meets the SQL `condition`. Raises LookupError, saying
        that it does not exist or `otherwise`, if it isn't."""
        updated = self._connection.execute(
            f"UPDATE shorts SET {changes} WHERE id = %s AND state = %s AND {condition}",
            (*params, short_id, state.value),
        ).rowcount
        if updated != 1:
            raise LookupError(f"Short {short_id} does not exist or {otherwise}.")

    def _to_short(self, row: tuple) -> Short:
        (short_id, video_id, key, state, settings, layout, skip_reason, attempts, failed_stage, error, video_path,
         *media, metadata) = row
        plays = self._connection.execute(
            """
            SELECT match_id, event_id, start_seconds, goal_seconds, end_seconds
            FROM short_plays
            WHERE short_id = %s
            ORDER BY play_order
            """,
            (short_id,),
        ).fetchall()
        return Short(
            id=short_id,
            video_id=video_id,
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


def short_key(video_id: int) -> str:
    """A new key for the video's short, which names its folders: the video's ID, so you can tell which it is, and a
    random part, so it differs from the folders of a DB recreated since, whose video IDs started over."""
    return f"v{video_id}-{secrets.token_hex(4)}"


def _to_event(event_id: int, event_type: str, order: int, frame: int, scorer_name: str, scorer_team: str,
              scorer_match: str, scorer: dict | None, by_recorded_player: bool, time_status: str,
              seconds_to_end: float | None, time_reason: str | None) -> ReplayEvent:
    return ReplayEvent(order, frame, scorer_name, scorer_team, ScorerMatch(scorer_match),
                       ReplayPlayer.from_dict(scorer) if scorer else None, by_recorded_player,
                       FrameTimeStatus(time_status), seconds_to_end, time_reason, EventType(event_type), event_id)


def _to_match_goals(match_id: int, status: str, token: str | None, problem: str | None,
                    goals: Sequence[ReplayEvent]) -> MatchGoals:
    if status != MatchStatus.RENDERED or token is None:
        return MatchGoals(match_id, CaptureState.UNAVAILABLE)
    if problem is not None:
        return MatchGoals(match_id, CaptureState.PROBLEM, problem=problem)
    return MatchGoals(match_id, CaptureState.COMPLETE, tuple(goals))
