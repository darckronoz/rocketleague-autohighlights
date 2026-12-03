"""Access to the `matches` table, which tracks each replay through the pipeline jobs."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

import psycopg

from autohighlights_common.jobs import require_env


class MatchStatus(StrEnum):
    READY = "ready"
    DOWNLOADED = "downloaded"
    RENDERED = "rendered"
    EDITED = "edited"
    UPLOADED = "uploaded"
    CLEANED = "cleaned"
    FAILED = "failed"


@dataclass(frozen=True)
class Match:
    id: int
    ballchasing_id: UUID
    download_url: str


class MatchRepository:
    def __init__(self, host: str, dbname: str, user: str, password: str):
        self._settings = {"host": host, "dbname": dbname, "user": user, "password": password}
        self._connection: psycopg.Connection | None = None

    @classmethod
    def from_env(cls) -> Self:
        return cls(
            host=require_env("POSTGRES_HOST"),
            dbname=require_env("POSTGRES_DB"),
            user=require_env("POSTGRES_USER"),
            password=require_env("POSTGRES_PASSWORD"),
        )

    def __enter__(self) -> Self:
        self._connection = psycopg.connect(**self._settings, autocommit=True)
        return self

    def __exit__(self, *exc_info) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def insert_if_new(self, ballchasing_id: str, download_url: str, pro_players: list[str]) -> bool:
        """Insert the replay as a ready match. Returns False if it is already tracked."""
        row = self._connection.execute(
            """
            INSERT INTO matches (ballchasing_id, download_url, pro_players, status)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (ballchasing_id) DO NOTHING
            RETURNING id
            """,
            (ballchasing_id, download_url, pro_players, MatchStatus.READY.value),
        ).fetchone()
        return row is not None

    @contextmanager
    def claim_next(self, status: MatchStatus) -> Iterator[Match | None]:
        """Lock the oldest match in `status` for the duration of the block, or yield None if there is none.

        Matches locked by another job are skipped. Changes made in the block are committed when it
        exits normally and rolled back if it raises, which leaves the match in `status` for a later run.
        """
        with self._connection.transaction():
            row = self._connection.execute(
                """
                SELECT id, ballchasing_id, download_url
                FROM matches
                WHERE status = %s
                ORDER BY created_at, id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (status.value,),
            ).fetchone()
            yield Match(*row) if row else None

    def update_status(self, match_id: int, status: MatchStatus) -> None:
        self._update(match_id, "UPDATE matches SET status = %s WHERE id = %s", (status.value, match_id))

    def mark_failed(self, match_id: int, error: str) -> None:
        self._update(
            match_id,
            "UPDATE matches SET status = %s, error = %s WHERE id = %s",
            (MatchStatus.FAILED.value, error, match_id),
        )

    def _update(self, match_id: int, query: str, params: tuple) -> None:
        if self._connection.execute(query, params).rowcount != 1:
            raise LookupError(f"Match {match_id} does not exist.")
