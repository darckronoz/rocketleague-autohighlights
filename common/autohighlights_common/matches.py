"""Access to the `matches` table, which tracks each replay through the pipeline jobs."""

from enum import StrEnum
from typing import Self

import psycopg

from autohighlights_common.jobs import require_env


class MatchStatus(StrEnum):
    READY = "ready"
    DOWNLOADED = "downloaded"
    RENDERED = "rendered"
    EDITED = "edited"
    UPLOADED = "uploaded"
    CLEANED = "cleaned"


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

    def update_status(self, ballchasing_id: str, status: MatchStatus) -> None:
        # TODO: implement when the downloader job needs to move matches past 'ready'.
        raise NotImplementedError
