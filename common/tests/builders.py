"""What the tests of the repositories share: a database of their own on a real Postgres, and the matches, videos and
goals they put in it."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from autohighlights_common.highlights import FrameTimeStatus, GoalCapture, ReplayEvent, ReplayPlayer, ScorerMatch
from autohighlights_common.matches import MatchPlayer, MatchStats, PlayerStats, ProPlayer, Replay
from autohighlights_common.repository import MatchRepository

DSN = os.getenv("REPOSITORY_TEST_DSN")
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
SEASON, PLAYLIST = 24, "ranked-doubles"
TOM = ProPlayer("tom", "steam", "1", "blue", on_winning_team=True)
POTATO = ProPlayer("Potato", "steam", "2", "orange")
TOM_IN_REPLAY = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")


@contextmanager
def new_database() -> Iterator[str]:
    """A new, empty database on the test server, as its DSN. It is dropped at the end."""
    name = f"autohighlights_test_{uuid4().hex}"
    with psycopg.connect(DSN, autocommit=True) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield make_conninfo(DSN, dbname=name)
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def migrate(dsn: str, *migrations: Path, down: bool = False) -> None:
    """Apply each migration's up section, or its down section, as dbmate does."""
    with psycopg.connect(dsn) as connection:
        for migration in migrations:
            up, rollback = migration.read_text(encoding="utf-8").split("-- migrate:down")
            connection.execute(rollback if down else up)


def table_columns(dsn: str, table: str) -> set[str]:
    with psycopg.connect(dsn) as connection:
        return {name for (name,) in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,)).fetchall()}


def replay(*pros: ProPlayer, hours_ago: float = 1, seconds: int = 300, game: str | None = None,
           season: int = SEASON, playlist: str = PLAYLIST, accounts: tuple[str, ...] | None = None) -> Replay:
    replay_id = str(uuid4())
    return Replay(replay_id, f"https://example/{replay_id}", pros or (TOM,), playlist, season,
                  NOW - timedelta(hours=hours_ago), seconds, game or replay_id, accounts)


def upload(game: Replay, seconds_later: int, seconds: int | None = None,
           accounts: tuple[str, ...] | None = None) -> Replay:
    """Another replay of the game's players, with IDs of its own, played `seconds_later`."""
    replay_id = str(uuid4())
    return replace(game, ballchasing_id=replay_id, download_url=f"https://example/{replay_id}",
                   rocket_league_id=replay_id, played_at=game.played_at + timedelta(seconds=seconds_later),
                   duration_seconds=seconds or game.duration_seconds, player_accounts=accounts or game.player_accounts)


def save(matches: MatchRepository, *replays: Replay) -> list[int]:
    for each in replays:
        assert matches.save_replay(each)
    return [matches._connection.execute("SELECT id FROM matches WHERE ballchasing_id = %s",
                                        (each.ballchasing_id,)).fetchone()[0] for each in replays]


def video(matches: MatchRepository, count: int = 2, player: ProPlayer = TOM) -> tuple[int, list[int]]:
    ids = save(matches, *(replay(player) for _ in range(count)))
    return matches.create_video(player, ids), ids


def stats(score: int, goals: int = 0) -> MatchStats:
    return MatchStats(False, (PlayerStats("steam", "1", "blue", score=score, goals=goals),))


def goal(order: int, **changes) -> ReplayEvent:
    """A goal of tom's, timed on the video, with `changes`."""
    return replace(ReplayEvent(order, 300 * order, "tom", "blue", ScorerMatch.RESOLVED, TOM_IN_REPLAY, True,
                               FrameTimeStatus.OK, -300.0 + 60 * order), **changes)


def capture(*events: ReplayEvent, token: str | None = None, problem: str | None = None) -> GoalCapture:
    return GoalCapture(token or uuid4().hex, 1, events, problem)


def render(matches: MatchRepository, match_id: int, score: int = 0, goals: GoalCapture | None = None) -> str | None:
    matches.mark_downloaded(match_id, stats(score))
    return matches.mark_rendered(match_id, [MatchPlayer("tom", "blue", pov=True)], goals or capture())
