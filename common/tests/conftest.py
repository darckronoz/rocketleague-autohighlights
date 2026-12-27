"""The repositories on a real Postgres. Their tests are skipped unless REPOSITORY_TEST_DSN says how to reach a server,
such as a throwaway container (see README.md). They make a database of their own there and drop it at the end."""

from collections.abc import Iterator

import pytest
from psycopg.conninfo import conninfo_to_dict

from autohighlights_common.highlights import HighlightRepository
from autohighlights_common.repository import MatchRepository

from builders import MIGRATIONS, migrate, new_database


@pytest.fixture(scope="module")
def database() -> Iterator[dict]:
    """A new database with every migration applied, as connection settings."""
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        settings = conninfo_to_dict(dsn)
        yield {"host": settings["host"], "port": int(settings.get("port", 5432)), "dbname": settings["dbname"],
               "user": settings["user"], "password": settings["password"]}


@pytest.fixture
def matches(database) -> Iterator[MatchRepository]:
    with MatchRepository(**database) as repository:
        repository._connection.execute("TRUNCATE matches, videos, match_files, video_files, replay_events, shorts, "
                                       "short_plays, tops, top_goals, top_clips RESTART IDENTITY")
        yield repository


@pytest.fixture
def highlights(database, matches) -> Iterator[HighlightRepository]:
    with HighlightRepository(**database) as repository:
        yield repository
