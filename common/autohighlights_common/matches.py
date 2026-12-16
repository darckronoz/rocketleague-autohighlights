"""Access to the `matches` table, which tracks each replay through the pipeline jobs."""

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from autohighlights_common.jobs import require_env

DEFAULT_PORT = 5432
# The matches waiting in a status, optionally only those without a video title yet.
WAITING_IN = "status = %s AND (video_title IS NULL OR NOT %s)"
# The edited matches with a title and description whose video or thumbnail YouTube doesn't have yet.
WAITING_UPLOAD = "status = %s AND video_title IS NOT NULL AND video_description IS NOT NULL AND NOT thumbnail_set"
# The columns `_to_match` reads.
MATCH_COLUMNS = "id, ballchasing_id, download_url, pro_players, replay_players, rendered_player, replay_stats"
# The match a job takes next: the oldest waiting in a status.
NEXT_MATCH_QUERY = f"""
    SELECT {MATCH_COLUMNS}
    FROM matches
    WHERE {WAITING_IN}
    ORDER BY created_at, id
    LIMIT 1
"""
# The oldest failed match whose files are still recorded, for the cleaner.
NEXT_FAILED_WITH_FILES_QUERY = f"""
    SELECT {MATCH_COLUMNS}
    FROM matches
    WHERE status = %s AND EXISTS (SELECT 1 FROM match_files WHERE match_files.match_id = matches.id)
    ORDER BY created_at, id
    LIMIT 1
"""
# Whether a connection holds the advisory lock that pg_try_advisory_lock(hashtext(name)) takes. pg_locks shows a lock
# on a bigint key as its high half in classid and its low half in objid, both unsigned, with objsubid 1.
LOCK_HELD_QUERY = """
    WITH lock AS (SELECT hashtext(%s)::bigint AS key)
    SELECT EXISTS (
        SELECT 1
        FROM pg_locks, lock
        WHERE pg_locks.locktype = 'advisory'
          AND pg_locks.granted
          AND pg_locks.objsubid = 1
          AND pg_locks.database = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND pg_locks.classid = ((lock.key >> 32) & 4294967295)::oid
          AND pg_locks.objid = (lock.key & 4294967295)::oid
    )
"""


class MatchStatus(StrEnum):
    READY = "ready"
    DOWNLOADED = "downloaded"
    RENDERED = "rendered"
    EDITED = "edited"
    UPLOADED = "uploaded"
    CLEANED = "cleaned"
    FAILED = "failed"
    # Its render needs someone at the PC. It goes back to its `resume_status` once the user says it can go on.
    WAITING_FOR_USER = "waiting_for_user"


class MatchFolder(StrEnum):
    """A data folder the jobs save a match's files in. Each job knows where the folder is on its own machine."""

    REPLAYS = "replays"
    RENDERS = "renders"
    EDITS = "edits"
    THUMBNAILS = "thumbnails"


@dataclass(frozen=True)
class MatchFile:
    """A file a job saved for a match, as stored in the `match_files` table: its folder and its name in it."""

    folder: MatchFolder
    name: str


class JsonbEntry:
    """A dataclass stored as an object of a JSONB array. Keys missing from the stored object take the field default."""

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        return cls(**{field.name: data[field.name] for field in fields(cls) if field.name in data})

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ProPlayer(JsonbEntry):
    """A pro player of a match, as stored in the `pro_players` JSONB array.

    Matches scraped before platform IDs were stored only have a name.
    """

    name: str
    platform: str | None = None
    platform_id: str | None = None
    team: str | None = None
    mvp: bool = False
    on_winning_team: bool = False

    def describe(self) -> str:
        return f"{self.name} ({self.platform}, {self.team}{', MVP' if self.mvp else ''})"


@dataclass(frozen=True)
class MatchPlayer(JsonbEntry):
    """A player of the rendered replay, as stored in the `replay_players` JSONB array.

    The name is the one the game shows. `pov` marks the player whose view was recorded.
    """

    name: str
    team: str
    pov: bool = False


@dataclass(frozen=True)
class PlayerStats(JsonbEntry):
    """What a player did in the replay, as stored in the `replay_stats` JSONB object. The platform ID is the one a
    ProPlayer has."""

    platform: str | None
    platform_id: str | None
    team: str
    score: int = 0
    goals: int = 0
    assists: int = 0
    saves: int = 0
    epic_saves: int = 0
    shots: int = 0
    flip_resets: int = 0
    demos_inflicted: int = 0
    demos_taken: int = 0


@dataclass(frozen=True)
class MatchStats:
    """The stats of the replay's players, as stored in the `replay_stats` JSONB object."""

    overtime: bool
    players: tuple[PlayerStats, ...]

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        return cls(data["overtime"], tuple(PlayerStats.from_dict(player) for player in data["players"]))

    def to_dict(self) -> dict:
        return asdict(self)

    def of(self, player: ProPlayer) -> PlayerStats | None:
        """The stats of `player`, found by platform ID, or None if they are not in the replay."""
        return next((stats for stats in self.players
                     if (stats.platform, stats.platform_id) == (player.platform, player.platform_id)), None)


@dataclass(frozen=True)
class Match:
    id: int
    ballchasing_id: UUID
    download_url: str
    pro_players: tuple[ProPlayer, ...]
    # Empty until the match is rendered.
    players: tuple[MatchPlayer, ...] = ()
    # The pro whose view was recorded, once the match is rendered.
    rendered_player: ProPlayer | None = None
    # None until the match is downloaded, and for the matches downloaded before the stats were stored.
    stats: MatchStats | None = None


@dataclass(frozen=True)
class MatchProgress:
    """What the jobs have written about a match: each job's run changes at least one of these, unless it failed
    without touching the match."""

    ballchasing_id: UUID
    status: MatchStatus
    render_attempts: int
    titled: bool
    thumbnail_set: bool
    error: str | None
    warning: str | None = None


@dataclass(frozen=True)
class WaitingMatch:
    """A match waiting for the user, and why."""

    match_id: int
    ballchasing_id: UUID
    reason: str


@dataclass(frozen=True)
class PendingUpload:
    """An edited match with a title and description, and how far its upload got.

    `publish_at` and `session_uri` are set once an upload session starts. `video_id` is set once YouTube has the video.
    """

    match_id: int
    ballchasing_id: UUID
    title: str
    description: str
    publish_at: datetime | None = None
    session_uri: str | None = None
    video_id: str | None = None


@dataclass(frozen=True)
class ProcessingUpload:
    """An edited match whose video and thumbnail YouTube has, waiting for YouTube to finish processing the video."""

    match_id: int
    ballchasing_id: UUID
    video_id: str


class MatchRepository:
    def __init__(self, host: str, dbname: str, user: str, password: str, port: int = DEFAULT_PORT):
        self._settings = {"host": host, "port": port, "dbname": dbname, "user": user, "password": password}
        self._connection: psycopg.Connection | None = None

    @classmethod
    def from_env(cls) -> Self:
        return cls(
            host=require_env("POSTGRES_HOST"),
            port=int(os.getenv("POSTGRES_PORT") or DEFAULT_PORT),
            dbname=require_env("POSTGRES_DB"),
            user=require_env("POSTGRES_USER"),
            password=require_env("POSTGRES_PASSWORD"),
        )

    @classmethod
    def check_connection(cls) -> None:
        """Connect to the DB with the settings from the environment, as a job does, then disconnect. Raises
        psycopg.Error if it can't."""
        with cls.from_env():
            pass

    def __enter__(self) -> Self:
        self._connection = psycopg.connect(**self._settings, autocommit=True)
        return self

    def __exit__(self, *exc_info) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def insert_if_new(self, ballchasing_id: str, download_url: str, pro_players: Sequence[ProPlayer]) -> bool:
        """Insert the replay as a ready match. Returns False if it is already tracked."""
        row = self._connection.execute(
            """
            INSERT INTO matches (ballchasing_id, download_url, pro_players, status)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (ballchasing_id) DO NOTHING
            RETURNING id
            """,
            (ballchasing_id, download_url, Jsonb([player.to_dict() for player in pro_players]), MatchStatus.READY.value),
        ).fetchone()
        return row is not None

    @contextmanager
    def claim_next(self, status: MatchStatus, without_title: bool = False) -> Iterator[Match | None]:
        """Lock the oldest match in `status` for the duration of the block, or yield None if there is none. With
        `without_title`, only matches that have no video title yet count.

        Matches locked by another job are skipped. Changes made in the block are committed when it
        exits normally and rolled back if it raises, which leaves the match in `status` for a later run.
        """
        with self._claim(NEXT_MATCH_QUERY, (status.value, without_title)) as match:
            yield match

    @contextmanager
    def claim_next_failed_with_files(self) -> Iterator[Match | None]:
        """Lock the oldest failed match that still has files recorded in `match_files`, as `claim_next` does."""
        with self._claim(NEXT_FAILED_WITH_FILES_QUERY, (MatchStatus.FAILED.value,)) as match:
            yield match

    def next_match(self, status: MatchStatus, without_title: bool = False) -> Match | None:
        """The match `claim_next` would take, without locking it."""
        row = self._connection.execute(NEXT_MATCH_QUERY, (status.value, without_title)).fetchone()
        return _to_match(row) if row else None

    def count_waiting(self, status: MatchStatus, without_title: bool = False) -> int:
        """How many matches `claim_next` could take, locked or not."""
        return self._connection.execute(
            f"SELECT count(*) FROM matches WHERE {WAITING_IN}", (status.value, without_title),
        ).fetchone()[0]

    def progress(self, match_id: int) -> MatchProgress:
        row = self._connection.execute(
            """
            SELECT ballchasing_id, status, render_attempts, video_title IS NOT NULL, thumbnail_set, error, warning
            FROM matches
            WHERE id = %s
            """,
            (match_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Match {match_id} does not exist.")
        ballchasing_id, status, render_attempts, titled, thumbnail_set, error, warning = row
        return MatchProgress(ballchasing_id, MatchStatus(status), render_attempts, titled, thumbnail_set, error,
                             warning)

    def update_status(self, match_id: int, status: MatchStatus) -> None:
        self._update(match_id, "UPDATE matches SET status = %s WHERE id = %s", (status.value, match_id))

    def mark_downloaded(self, match_id: int, stats: MatchStats) -> None:
        self._update(
            match_id,
            "UPDATE matches SET status = %s, replay_stats = %s WHERE id = %s",
            (MatchStatus.DOWNLOADED.value, Jsonb(stats.to_dict()), match_id),
        )

    def mark_rendered(self, match_id: int, player: ProPlayer, players: Sequence[MatchPlayer]) -> None:
        self._update(
            match_id,
            "UPDATE matches SET status = %s, rendered_player = %s, replay_players = %s WHERE id = %s",
            (
                MatchStatus.RENDERED.value,
                Jsonb(player.to_dict()),
                Jsonb([entry.to_dict() for entry in players]),
                match_id,
            ),
        )

    def add_render_attempt(self, match_id: int) -> int:
        """Count a failed render attempt and return how many there have been."""
        row = self._connection.execute(
            "UPDATE matches SET render_attempts = render_attempts + 1 WHERE id = %s RETURNING render_attempts",
            (match_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Match {match_id} does not exist.")
        return row[0]

    def mark_failed(self, match_id: int, error: str) -> None:
        self._update(
            match_id,
            "UPDATE matches SET status = %s, error = %s WHERE id = %s",
            (MatchStatus.FAILED.value, error, match_id),
        )

    def add_files(self, match_id: int, folder: MatchFolder, names: Sequence[str]) -> None:
        """Record files saved for the match in `folder`, for the cleaner to delete. Files already recorded are kept."""
        self._connection.execute(
            """
            INSERT INTO match_files (match_id, folder, name)
            SELECT %s, %s, unnest(%s::text[])
            ON CONFLICT DO NOTHING
            """,
            (match_id, folder.value, list(names)),
        )

    def forget_files(self, match_id: int) -> None:
        """Delete the match's rows in `match_files`, once its files are gone."""
        self._connection.execute("DELETE FROM match_files WHERE match_id = %s", (match_id,))

    def files(self, match_id: int) -> list[MatchFile]:
        rows = self._connection.execute(
            "SELECT folder, name FROM match_files WHERE match_id = %s ORDER BY folder, name",
            (match_id,),
        ).fetchall()
        return [MatchFile(MatchFolder(folder), name) for folder, name in rows]

    def video_titles(self) -> set[str]:
        """The titles given to the matches' videos so far."""
        rows = self._connection.execute("SELECT video_title FROM matches WHERE video_title IS NOT NULL").fetchall()
        return {title for (title,) in rows}

    def set_metadata(self, match_id: int, title: str, description: str, warning: str | None = None) -> None:
        """Give the match's video its YouTube title and description, which lets the uploader take it. `warning` is a
        problem that didn't stop the match, such as the LLM writing nothing usable."""
        self._update(
            match_id,
            "UPDATE matches SET video_title = %s, video_description = %s, warning = %s WHERE id = %s",
            (title, description, warning, match_id),
        )

    def try_lock(self, name: str) -> bool:
        """Take the lock called `name` until the connection closes. Returns False if another connection holds it."""
        return self._connection.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (name,)).fetchone()[0]

    def lock_held(self, name: str) -> bool:
        """Whether any connection holds the lock called `name`, as `try_lock` takes it, without taking it: taking it,
        even for an instant, could make a run that starts then believe another run holds it."""
        return self._connection.execute(LOCK_HELD_QUERY, (name,)).fetchone()[0]

    def count_by_status(self) -> dict[MatchStatus, int]:
        """How many matches are in each status, 0 for a status no match is in."""
        rows = self._connection.execute("SELECT status, count(*) FROM matches GROUP BY status").fetchall()
        return {status: 0 for status in MatchStatus} | {MatchStatus(status): count for status, count in rows}

    def next_upload(self) -> PendingUpload | None:
        """The oldest edited match with a title and description whose thumbnail is not set yet. Matches whose upload
        already started come first."""
        row = self._connection.execute(
            f"""
            SELECT id, ballchasing_id, video_title, video_description, publish_at, upload_session_uri, youtube_video_id
            FROM matches
            WHERE {WAITING_UPLOAD}
            ORDER BY youtube_video_id IS NULL, upload_session_uri IS NULL, created_at, id
            LIMIT 1
            """,
            (MatchStatus.EDITED.value,),
        ).fetchone()
        return PendingUpload(*row) if row else None

    def count_uploads(self) -> int:
        """How many matches wait for the uploader, as `next_upload` takes them."""
        return self._connection.execute(
            f"SELECT count(*) FROM matches WHERE {WAITING_UPLOAD}", (MatchStatus.EDITED.value,),
        ).fetchone()[0]

    def taken_slots(self, since: datetime) -> set[datetime]:
        """The publish times reserved at or after `since`."""
        rows = self._connection.execute("SELECT publish_at FROM matches WHERE publish_at >= %s", (since,)).fetchall()
        return {publish_at for (publish_at,) in rows}

    def start_upload(self, match_id: int, publish_at: datetime, session_uri: str) -> None:
        self._update(
            match_id,
            "UPDATE matches SET publish_at = %s, upload_session_uri = %s WHERE id = %s",
            (publish_at, session_uri, match_id),
        )

    def reset_upload(self, match_id: int) -> None:
        """Forget an upload session that YouTube never finished, and free its slot."""
        self._update(
            match_id,
            "UPDATE matches SET publish_at = NULL, upload_session_uri = NULL WHERE id = %s",
            (match_id,),
        )

    def set_youtube_video(self, match_id: int, video_id: str) -> None:
        self._update(
            match_id,
            "UPDATE matches SET youtube_video_id = %s, upload_session_uri = NULL WHERE id = %s",
            (video_id, match_id),
        )

    def mark_thumbnail_set(self, match_id: int) -> None:
        """Record that YouTube has the match's video and its thumbnail, so it only waits for YouTube's processing."""
        self._update(match_id, "UPDATE matches SET thumbnail_set = true WHERE id = %s", (match_id,))

    def processing_uploads(self) -> list[ProcessingUpload]:
        """The edited matches whose video and thumbnail YouTube has, oldest first."""
        rows = self._connection.execute(
            """
            SELECT id, ballchasing_id, youtube_video_id
            FROM matches
            WHERE status = %s AND youtube_video_id IS NOT NULL AND thumbnail_set
            ORDER BY created_at, id
            """,
            (MatchStatus.EDITED.value,),
        ).fetchall()
        return [ProcessingUpload(*row) for row in rows]

    def mark_upload_failed(self, match_id: int, error: str) -> None:
        """Mark a match that YouTube refused, or could not process, as failed, and free its slot."""
        self._update(
            match_id,
            """
            UPDATE matches SET status = %s, error = %s, publish_at = NULL, upload_session_uri = NULL
            WHERE id = %s
            """,
            (MatchStatus.FAILED.value, error, match_id),
        )

    def skip_thumbnail(self, match_id: int, warning: str) -> None:
        """Record that the match's video goes out without its thumbnail, which YouTube refused, and why. It then only
        waits for YouTube's processing, as if the thumbnail were set."""
        self._update(match_id, "UPDATE matches SET thumbnail_set = true, warning = %s WHERE id = %s",
                     (warning, match_id))

    def wait_for_user(self, match_id: int, reason: str) -> None:
        """Set the match aside until the user says it can go on. It keeps the status it goes back to."""
        self._update(
            match_id,
            "UPDATE matches SET resume_status = status, status = %s, error = %s WHERE id = %s",
            (MatchStatus.WAITING_FOR_USER.value, reason, match_id),
        )

    def waiting_for_user(self) -> list[WaitingMatch]:
        """The matches waiting for the user, oldest first."""
        rows = self._connection.execute(
            "SELECT id, ballchasing_id, error FROM matches WHERE status = %s ORDER BY created_at, id",
            (MatchStatus.WAITING_FOR_USER.value,),
        ).fetchall()
        return [WaitingMatch(*row) for row in rows]

    def resume_waiting(self) -> int:
        """Put every match waiting for the user back in the status it waited in. Returns how many there were."""
        return self._connection.execute(
            "UPDATE matches SET status = resume_status, resume_status = NULL, error = NULL WHERE status = %s",
            (MatchStatus.WAITING_FOR_USER.value,),
        ).rowcount

    @contextmanager
    def _claim(self, query: str, params: tuple) -> Iterator[Match | None]:
        with self._connection.transaction():
            row = self._connection.execute(query + "FOR UPDATE SKIP LOCKED", params).fetchone()
            yield _to_match(row) if row else None

    def _update(self, match_id: int, query: str, params: tuple) -> None:
        if self._connection.execute(query, params).rowcount != 1:
            raise LookupError(f"Match {match_id} does not exist.")


def _to_match(row: tuple) -> Match:
    match_id, ballchasing_id, download_url, pro_players, replay_players, rendered_player, replay_stats = row
    return Match(
        id=match_id,
        ballchasing_id=ballchasing_id,
        download_url=download_url,
        pro_players=tuple(ProPlayer.from_dict(player) for player in pro_players),
        players=tuple(MatchPlayer.from_dict(player) for player in replay_players or ()),
        rendered_player=ProPlayer.from_dict(rendered_player) if rendered_player else None,
        stats=MatchStats.from_dict(replay_stats) if replay_stats else None,
    )
