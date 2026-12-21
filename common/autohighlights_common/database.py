"""The connection to the pipeline's Postgres DB, which each repository opens with the same settings."""

import os
from typing import Self

import psycopg

from autohighlights_common.jobs import require_env

DEFAULT_PORT = 5432


class Database:
    """A repository's connection, open within a `with` block. Statements run in autocommit, unless a method groups
    them in a transaction."""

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
