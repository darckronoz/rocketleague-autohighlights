"""The repository on a real Postgres. Skipped unless REPOSITORY_TEST_DSN says how to reach a server, such as a
throwaway container (see README.md). The tests make a database of their own there and drop it at the end."""

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from autohighlights_common.highlights import (
    CaptureState,
    FrameTimeStatus,
    GoalCapture,
    GoalScore,
    HighlightRepository,
    MatchGoals,
    PackagedShort,
    PendingShortUpload,
    ProcessingShort,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    Short,
    ShortCounts,
    ShortLayout,
    ShortMedia,
    ShortPick,
    ShortPlay,
    ShortProgress,
    ShortQueue,
    ShortSources,
    ShortStage,
    ShortState,
    ShotSurface,
    SkipReason,
    SourcePlay,
)
from autohighlights_common.matches import (
    PRIVATE_PLAYLIST,
    Eligibility,
    Match,
    MatchFile,
    MatchFolder,
    MatchPlayer,
    MatchStats,
    MatchStatus,
    Player,
    PlayerStats,
    ProPlayer,
    Replay,
)
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import VideoQueue, VideoStatus

DSN = os.getenv("REPOSITORY_TEST_DSN")
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
SHORTS_MIGRATION = MIGRATIONS / "20261221180000_add_shorts.sql"
ONE_SHORT_PER_MATCH_MIGRATION = MIGRATIONS / "20261222180000_one_short_per_match.sql"
SHORT_UPLOADS_MIGRATION = MIGRATIONS / "20261223000000_add_short_uploads.sql"
GOAL_SCORES_MIGRATION = MIGRATIONS / "20261226220000_add_goal_scores.sql"
PLAYER_ACCOUNTS_MIGRATION = MIGRATIONS / "20261222200000_add_player_accounts.sql"
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
SEASON, PLAYLIST = 24, "ranked-doubles"
TOM = ProPlayer("tom", "steam", "1", "blue", on_winning_team=True)
POTATO = ProPlayer("Potato", "steam", "2", "orange")
# A pro of no listed player.
STRANGER = ProPlayer("stranger", "steam", "9", "orange")
# What the scraper takes, with tom and Potato listed.
ELIGIBLE = Eligibility((TOM.account_id, POTATO.account_id), (PLAYLIST, PRIVATE_PLAYLIST), NOW - timedelta(days=30),
                       120)
# The accounts of a private match, 2 on each team.
FOUR = tuple(sorted(f"steam:{number}" for number in range(1, 5)))
TOM_IN_REPLAY = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")
SHORTS = example_settings(EditorJobSettings).shorts

pytestmark = pytest.mark.skipif(not DSN, reason="REPOSITORY_TEST_DSN is not set")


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
                                       "short_plays RESTART IDENTITY")
        yield repository


@pytest.fixture
def highlights(database, matches) -> Iterator[HighlightRepository]:
    with HighlightRepository(**database) as repository:
        yield repository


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


def edited_video(matches: MatchRepository) -> int:
    video_id, ids = video(matches)
    for match_id in ids:
        render(matches, match_id)
    matches.update_video_status(video_id, VideoStatus.EDITED)
    return video_id


def test_a_replay_is_saved_once_and_waits_for_a_video(matches):
    new = replay(TOM, POTATO, seconds=345, accounts=("steam:1", "steam:2", "steam:3", "steam:4"))

    assert matches.save_replay(new)
    assert not matches.save_replay(new)

    [saved] = matches.unused_replays(ELIGIBLE)
    assert (str(saved.ballchasing_id), saved.pro_players, saved.played_at, saved.duration_seconds, saved.playlist,
            saved.player_accounts) == (new.ballchasing_id, (TOM, POTATO), new.played_at, 345, PLAYLIST,
                                       new.player_accounts)
    assert matches.count_unused_replays(ELIGIBLE) == 1


def test_a_replay_saved_again_keeps_the_players_it_was_saved_with(matches):
    first = replay(TOM)
    save(matches, first)

    assert not matches.save_replay(replace(first, pro_players=(TOM, POTATO), player_accounts=FOUR))

    [saved] = matches.unused_replays(ELIGIBLE)
    assert (saved.pro_players, saved.player_accounts) == ((TOM,), None)


def test_unused_replays_are_those_a_new_video_may_use_newest_first(matches):
    old, new, private = save(matches, replay(hours_ago=30), replay(hours_ago=2),
                             replay(POTATO, hours_ago=3, playlist=PRIVATE_PLAYLIST, accounts=FOUR))
    save(matches,
         replay(STRANGER, hours_ago=0.5),
         replay(hours_ago=31 * 24),
         replay(seconds=119),
         replay(playlist="ranked-standard"),
         replay(playlist=PRIVATE_PLAYLIST),
         replay(playlist=PRIVATE_PLAYLIST, accounts=FOUR[:3]))

    assert [saved.match_id for saved in matches.unused_replays(ELIGIBLE)] == [new, private, old]
    assert matches.count_unused_replays(ELIGIBLE) == 3


def test_a_playlist_left_out_of_the_settings_is_never_used_even_once_saved(matches):
    ranked, _ = save(matches, replay(), replay(playlist=PRIVATE_PLAYLIST, accounts=FOUR))
    ranked_only = replace(ELIGIBLE, playlists=(PLAYLIST,))

    assert [saved.match_id for saved in matches.unused_replays(ranked_only)] == [ranked]
    assert matches.count_unused_replays(ranked_only) == 1


def test_a_replay_counts_from_since_itself_and_from_the_shortest_length(matches):
    since = NOW - timedelta(hours=10)
    on_time, long_enough = save(matches, replay(hours_ago=10), replay(seconds=120))

    assert {saved.match_id for saved in matches.unused_replays(replace(ELIGIBLE, since=since))} == {
        on_time, long_enough}


def test_last_videos_says_when_each_player_last_got_a_video_that_did_not_fail(matches):
    older, _ = video(matches)
    newer, _ = video(matches)
    failed, _ = video(matches, player=POTATO)
    for video_id, hours_ago in ((older, 3), (newer, 2), (failed, 1)):
        matches._connection.execute("UPDATE videos SET created_at = %s WHERE id = %s",
                                    (NOW - timedelta(hours=hours_ago), video_id))
    matches.mark_video_failed(failed, "refused")

    assert matches.last_videos() == {TOM.account: NOW - timedelta(hours=2)}


def test_a_game_uploaded_twice_counts_once_and_not_at_all_once_a_video_uses_it(matches):
    first, _, other = save(matches, replay(game="same"), replay(game="same"), replay())
    assert {saved.match_id for saved in matches.unused_replays(ELIGIBLE)} == {first, other}

    matches.create_video(TOM, [first])

    assert [saved.match_id for saved in matches.unused_replays(ELIGIBLE)] == [other]


def test_a_game_uploaded_twice_with_two_ids_counts_once_by_its_players_and_not_at_all_once_a_video_uses_it(matches):
    game = replay(playlist=PRIVATE_PLAYLIST, accounts=FOUR)
    first, _, rematch = save(matches, game, upload(game, seconds_later=1), upload(game, seconds_later=600))
    assert {saved.match_id for saved in matches.unused_replays(ELIGIBLE)} == {first, rematch}
    assert matches.count_unused_replays(ELIGIBLE) == 2

    matches.create_video(TOM, [first])

    assert [saved.match_id for saved in matches.unused_replays(ELIGIBLE)] == [rematch]


@pytest.mark.parametrize("seconds_later, seconds, games", [(0, 300, 1), (-1, 300, 1), (199, 200, 1), (-199, 200, 1),
                                                           (200, 200, 2), (-200, 200, 2)])
def test_replays_of_the_same_players_are_one_game_while_closer_than_the_shorter_one_lasts(matches, seconds_later,
                                                                                            seconds, games):
    game = replay(accounts=FOUR, seconds=300)
    save(matches, game, upload(game, seconds_later, seconds))

    assert len(matches.unused_replays(ELIGIBLE)) == games


def test_replays_played_at_once_are_of_other_games_without_the_same_known_players(matches):
    game = replay(accounts=FOUR)
    unknown = replay()
    save(matches, game, upload(game, 0, accounts=FOUR[:3] + ("steam:7",)), unknown, upload(unknown, 0))

    assert len(matches.unused_replays(ELIGIBLE)) == 4


def test_the_other_replay_of_a_game_can_be_used_when_the_first_one_fails(matches):
    first, second = save(matches, replay(game="same"), replay(game="same"))
    matches.create_video(TOM, [first])
    with matches.claim_next(MatchStatus.READY) as match:
        matches.mark_match_failed(match, "gone")

    assert [saved.match_id for saved in matches.unused_replays(ELIGIBLE)] == [second]


def test_a_match_scraped_before_the_details_were_stored_gets_them_and_keeps_its_video(matches):
    """So the other replay of a game that already has a video is never used."""
    tracked, copy = replay(game="same"), replay(game="same")
    video_id = matches.create_video(TOM, save(matches, tracked))
    matches._connection.execute("UPDATE matches SET duration_seconds = NULL, rocket_league_id = NULL")
    save(matches, copy)
    assert len(matches.unused_replays(ELIGIBLE)) == 1

    assert not matches.save_replay(tracked)

    assert matches.unused_replays(ELIGIBLE) == []
    assert matches.videos_in_progress() == [video_id]


def test_create_video_makes_its_matches_ready_for_the_player(matches):
    ids = save(matches, replay(TOM, POTATO), replay(POTATO))

    video_id = matches.create_video(POTATO, ids)

    assert matches.video_progress(video_id).player == Player("Potato", "steam", "2")
    assert matches.video_progress(video_id).label == f"{video_id} (Potato)"
    with matches.claim_next(MatchStatus.READY) as match:
        assert (match.id, match.video_id, match.player) == (ids[0], video_id, POTATO)


def test_a_match_says_its_playlist_and_when_it_was_played(matches):
    game = replay(playlist=PRIVATE_PLAYLIST, accounts=FOUR, hours_ago=5)
    video_id = matches.create_video(TOM, save(matches, game))

    with matches.claim_next(MatchStatus.READY) as match:
        assert (match.video_id, match.playlist, match.played_at) == (video_id, PRIVATE_PLAYLIST, game.played_at)


def test_create_video_makes_nothing_if_a_match_is_already_used(matches):
    ids = save(matches, replay(), replay())
    matches.create_video(TOM, ids[:1])

    with pytest.raises(LookupError):
        matches.create_video(TOM, ids)

    assert matches.videos_in_progress() == [1]
    assert matches.match_progress(ids[1]).status == MatchStatus.PENDING


def test_the_matches_of_the_oldest_video_go_first(matches):
    newer = save(matches, replay(), replay())
    first, first_ids = video(matches)
    second = matches.create_video(TOM, newer)

    assert matches.next_match(MatchStatus.READY).id == first_ids[0]
    assert matches.count_matches(MatchStatus.READY) == 4
    assert matches.count_matches(MatchStatus.READY, [second]) == 2
    assert matches.count_matches(MatchStatus.READY, []) == 0


def test_a_claimed_match_is_skipped_by_another_job_and_rolled_back_if_the_job_fails(matches, database):
    _, ids = video(matches)

    with pytest.raises(RuntimeError), matches.claim_next(MatchStatus.READY) as match:
        matches.mark_downloaded(match.id, stats(0))
        with MatchRepository(**database) as other, other.claim_next(MatchStatus.READY) as next_one:
            assert next_one.id == ids[1]
        raise RuntimeError

    assert matches.match_progress(ids[0]).status == MatchStatus.READY


def test_the_editor_gets_a_video_once_every_match_is_rendered_best_match_first(matches):
    video_id, (worse, best) = video(matches)
    render(matches, worse, score=200)
    with matches.claim_next_video(VideoQueue.EDIT) as nothing:
        assert nothing is None

    render(matches, best, score=700)

    assert matches.next_video(VideoQueue.EDIT) == video_id
    assert matches.count_videos(VideoQueue.EDIT, [video_id]) == 1
    with matches.claim_next_video(VideoQueue.EDIT) as ready:
        assert [match.id for match in ready.matches] == [best, worse]
        assert ready.matches[0].players == (MatchPlayer("tom", "blue", pov=True),)


def test_a_failed_match_leaves_its_video_incomplete_and_out_of_line(matches):
    video_id, (kept, lost) = video(matches)
    render(matches, kept)
    with matches.claim_next(MatchStatus.READY) as match:
        assert match.id == lost
        matches.mark_match_failed(match, "corrupted")

    assert matches.match_progress(lost).failed
    progress = matches.video_progress(video_id)
    assert progress.failed and progress.status == VideoStatus.INCOMPLETE
    assert progress.error.endswith("corrupted")
    assert matches.videos_in_progress() == []
    assert matches.next_video(VideoQueue.EDIT) is None
    [incomplete] = matches.incomplete_videos()
    assert incomplete.id == video_id
    assert [(saved.match_id, saved.playlist) for saved in incomplete.replays] == [(kept, PLAYLIST)]


def test_the_other_matches_of_an_incomplete_video_wait_until_it_is_repaired(matches):
    video_id, _ = video(matches, count=3)
    with matches.claim_next(MatchStatus.READY) as match:
        matches.mark_match_failed(match, "gone")
    assert matches.next_match(MatchStatus.READY) is None

    matches.repair_video(video_id, save(matches, replay()))

    assert matches.count_matches(MatchStatus.READY) == 3
    assert matches.video_progress(video_id).error is None
    assert matches.count_incomplete_videos() == 0


def test_the_matches_of_a_released_video_wait_for_another_one_and_their_files_can_go(matches):
    video_id, (kept, _) = video(matches)
    render(matches, kept)
    matches.add_match_files(kept, MatchFolder.RENDERS, ["a.mp4"])
    with matches.claim_next(MatchStatus.READY) as match:
        matches.mark_match_failed(match, "gone")

    matches.release_video(video_id)

    assert [saved.match_id for saved in matches.unused_replays(ELIGIBLE)] == [kept]
    with pytest.raises(LookupError):
        matches.video_progress(video_id)
    with matches.claim_next_unused_with_files() as (match_id, progress):
        assert (match_id, progress.status) == (kept, MatchStatus.PENDING)
        matches.forget_match_files(match_id)
    with matches.claim_next_unused_with_files() as nothing:
        assert nothing is None


def test_videos_in_progress_go_from_the_closest_to_youtube_to_the_furthest(matches):
    to_download, _ = video(matches)
    to_render, ids = video(matches)
    for match_id in ids:
        matches.mark_downloaded(match_id, stats(0))
    to_edit, ids = video(matches)
    for match_id in ids:
        render(matches, match_id)
    to_title, to_upload, uploading, done = (edited_video(matches) for _ in range(4))
    for video_id in (to_upload, uploading, done):
        matches.set_metadata(video_id, f"Title {video_id}", "Description")
    matches.start_upload(uploading, NOW, "https://session")
    matches.set_youtube_video(done, "youtube")
    matches.mark_thumbnail_set(done)

    assert matches.videos_in_progress() == [uploading, to_upload, to_title, to_edit, to_render, to_download]
    assert matches.next_upload().id == uploading
    assert [upload.id for upload in matches.processing_uploads()] == [done]


def test_a_video_set_aside_for_the_user_waits_until_they_say_so(matches):
    video_id, _ = video(matches)

    matches.wait_for_user(video_id, "Lost focus.")

    assert matches.next_match(MatchStatus.READY) is None
    assert matches.videos_in_progress() == []
    [waiting] = matches.waiting_for_user()
    assert (waiting.id, waiting.reason) == (video_id, "Lost focus.")

    assert matches.resume_waiting() == 1
    assert matches.videos_in_progress() == [video_id]
    assert matches.video_progress(video_id).error is None


def test_an_upload_keeps_its_slot_until_the_video_fails(matches):
    video_id = edited_video(matches)
    matches.set_metadata(video_id, "Title", "Description", warning="From the settings")
    matches.start_upload(video_id, NOW, "https://session")
    upload = matches.next_upload()
    assert (upload.title, upload.publish_at, upload.session_uri) == ("Title", NOW, "https://session")
    assert matches.taken_slots(NOW) == {NOW}
    assert matches.video_titles(TOM) == {"Title"}
    assert matches.video_titles(POTATO) == set()
    assert matches.video_progress(video_id).warning == "From the settings"

    matches.mark_video_failed(video_id, "refused")

    assert matches.taken_slots(NOW) == set()
    assert matches.next_upload() is None
    assert matches.unused_replays(ELIGIBLE) == []


def test_the_cleaner_gets_uploaded_videos_and_failed_ones_until_their_files_are_forgotten(matches):
    uploaded, failed = edited_video(matches), edited_video(matches)
    matches.update_video_status(uploaded, VideoStatus.UPLOADED)
    matches.mark_video_failed(failed, "refused")
    with matches.claim_next_video(VideoQueue.CLEAN_FAILED) as nothing:
        assert nothing is None
    with matches.claim_next_video(VideoQueue.CLEAN) as video_to_clean:
        assert video_to_clean.id == uploaded

    matches.add_video_files(failed, MatchFolder.EDITS, ["2.mp4"])
    assert matches.video_files(failed) == [MatchFile(MatchFolder.EDITS, "2.mp4")]
    with matches.claim_next_video(VideoQueue.CLEAN_FAILED) as video_to_clean:
        match_id = video_to_clean.matches[0].id
        matches.add_match_files(match_id, MatchFolder.REPLAYS, ["a.replay"])
        matches.forget_video_files(failed)

    assert matches.video_files(failed) == matches.match_files(match_id) == []
    assert matches.next_video(VideoQueue.CLEAN_FAILED) is None


def test_render_attempts_add_up(matches):
    _, ids = video(matches)

    assert [matches.add_render_attempt(ids[0]) for _ in range(2)] == [1, 2]


def test_counts_by_status(matches):
    video(matches)
    edited_video(matches)
    with matches.claim_next(MatchStatus.READY) as match:
        matches.mark_match_failed(match, "gone")

    counts = matches.count_videos_by_status()

    assert (counts[VideoStatus.INCOMPLETE], counts[VideoStatus.EDITED], counts[VideoStatus.CLEANED]) == (1, 1, 0)
    assert matches.count_failed_matches() == 1


# --- The goals of the rendered matches ---

def saved(goals: tuple[ReplayEvent, ...]) -> list[ReplayEvent]:
    """The goals without their row's ID, as they were before they were saved."""
    assert all(isinstance(each.id, int) for each in goals)
    return [replace(each, id=None) for each in goals]


def event_rows(matches: MatchRepository, match_id: int) -> list[tuple[str, int]]:
    return matches._connection.execute("SELECT render_token, event_order FROM replay_events WHERE match_id = %s "
                                       "ORDER BY id", (match_id,)).fetchall()


def test_a_complete_capture_saves_every_goal_with_its_credit_and_its_time(matches, highlights):
    _, (match_id, _) = video(matches)
    goals = (
        goal(1),
        goal(2, scorer_name="Potato", scorer_team="orange", scorer_match=ScorerMatch.NOT_FOUND, scorer=None,
             by_recorded_player=False),
        goal(3, time_status=FrameTimeStatus.OUTSIDE_SPAN, seconds_to_end=None,
             time_reason="Frame 900 showed 0.50 s after the recording stopped."),
    )

    assert render(matches, match_id, goals=capture(*goals)) is None

    match_goals = highlights.match_goals(match_id)
    assert (match_goals.match_id, match_goals.state, match_goals.problem) == (match_id, CaptureState.COMPLETE, None)
    assert saved(match_goals.goals) == list(goals)


def test_each_goal_keeps_its_score_or_why_it_has_none(matches, highlights):
    _, (match_id, _) = video(matches)
    goals = [goal(1, score=GoalScore(ShotSurface.AIR, 864.2, 2, 4)),
             goal(2, score=GoalScore(ShotSurface.WALL, 700.0, 0, 1)),
             goal(3, score_problem="The cars log ends before the recording did."), goal(4)]

    assert render(matches, match_id, goals=capture(*goals)) is None

    assert saved(highlights.match_goals(match_id).goals) == goals


@pytest.mark.parametrize("change", [
    "points = NULL", "shot_surface = NULL", "shot_height = NULL", "shot_resets = NULL", "points = 0",
    "shot_resets = -1", "shot_surface = 'ceiling'", "shot_height = 'NaN'", "shot_height = 'Infinity'",
    "score_problem = 'why'", "scorer_match = 'not_found', scorer = NULL, by_recorded_player = false",
])
def test_a_goal_s_score_is_whole_and_its_scorer_known(matches, change):
    _, (match_id, _) = video(matches)
    render(matches, match_id, goals=capture(goal(1, score=GoalScore(ShotSurface.AIR, 864.2, 1, 3))))

    with pytest.raises(psycopg.errors.CheckViolation, match="replay_events_"):
        matches._connection.execute(f"UPDATE replay_events SET {change}")


def test_the_goal_scores_migration_keeps_the_goals_either_way():
    with new_database() as dsn:
        migrate(dsn, *sorted(set(MIGRATIONS.glob("*.sql")) - {GOAL_SCORES_MIGRATION}))
        with psycopg.connect(dsn) as connection:
            connection.execute("INSERT INTO matches (ballchasing_id, download_url, pro_players) "
                               "VALUES (%s, 'https://example/replay', '[]')", (uuid4(),))
            connection.execute("INSERT INTO replay_events (match_id, render_token, event_type, event_order, frame, "
                               "scorer_name, scorer_team, scorer_match, by_recorded_player, time_status, "
                               "seconds_to_end) VALUES (1, %s, 'goal', 1, 300, 'tom', 'blue', 'not_found', false, "
                               "'ok', -40)", (uuid4().hex,))
        columns = table_columns(dsn, "replay_events")

        migrate(dsn, GOAL_SCORES_MIGRATION)
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT count(*), count(points), count(score_problem) FROM replay_events"
                                      ).fetchone() == (1, 0, 0)

        migrate(dsn, GOAL_SCORES_MIGRATION, down=True)
        assert table_columns(dsn, "replay_events") == columns
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT count(*) FROM replay_events").fetchone() == (1,)


def test_a_match_without_goals_is_a_complete_capture(matches, highlights):
    _, (match_id, _) = video(matches)

    assert render(matches, match_id) is None

    assert highlights.match_goals(match_id).state == CaptureState.COMPLETE
    assert highlights.match_goals(match_id).goals == ()


def test_a_capture_problem_is_saved_without_goals(matches, highlights):
    _, (match_id, _) = video(matches)
    problem = "The frames log ends 2.00 s before the recording did."

    assert render(matches, match_id, goals=capture(problem=problem)) == problem

    assert highlights.match_goals(match_id) == MatchGoals(match_id, CaptureState.PROBLEM, problem=problem)
    assert event_rows(matches, match_id) == []


def test_matches_not_rendered_or_rendered_before_goals_were_captured_give_no_goals_without_failing(matches, highlights):
    _, (old, waiting) = video(matches)
    render(matches, old, goals=capture(goal(1)))
    matches._connection.execute("UPDATE matches SET render_token = NULL, events_version = NULL WHERE id = %s", (old,))

    assert [highlights.match_goals(match_id) for match_id in (waiting, old)] == [
        MatchGoals(waiting, CaptureState.UNAVAILABLE), MatchGoals(old, CaptureState.UNAVAILABLE)]


def test_match_goals_refuses_a_match_that_does_not_exist(highlights):
    with pytest.raises(LookupError, match="Match 404 does not exist"):
        highlights.match_goals(404)


def test_saving_the_same_capture_twice_adds_nothing(matches, highlights):
    _, (match_id, _) = video(matches)
    goals = capture(goal(1), goal(2))

    render(matches, match_id, goals=goals)
    matches.mark_rendered(match_id, [MatchPlayer("tom", "blue", pov=True)], goals)

    assert event_rows(matches, match_id) == [(goals.token, 1), (goals.token, 2)]
    assert len(highlights.match_goals(match_id).goals) == 2


def test_goals_the_db_refuses_leave_the_match_rendered_with_the_reason(matches, highlights):
    _, (match_id, _) = video(matches)

    problem = render(matches, match_id, goals=capture(goal(1), goal(2, seconds_to_end=1.5)))

    assert problem.startswith("Saving the goals failed: new row for relation \"replay_events\" violates check "
                              "constraint \"replay_events_seconds_to_end_check\"")
    assert matches.match_progress(match_id).status == MatchStatus.RENDERED
    assert highlights.match_goals(match_id).state == CaptureState.PROBLEM
    assert event_rows(matches, match_id) == []


def test_the_goals_stay_once_the_cleaner_deleted_the_match_s_files(matches, highlights):
    video_id, (match_id, _) = video(matches)
    render(matches, match_id, goals=capture(goal(1)))
    matches.add_match_files(match_id, MatchFolder.RENDERS, ["a.mp4", "a.events.json"])

    matches.forget_match_files(match_id)
    matches.forget_video_files(video_id)

    assert len(highlights.match_goals(match_id).goals) == 1


def short_pick(matches: MatchRepository, highlights: HighlightRepository, match_id: int) -> ShortPick:
    """A pick of the first goal of the match, rendered with one goal of tom's."""
    render(matches, match_id, goals=capture(goal(1)))
    event = highlights.match_goals(match_id).goals[0]
    return ShortPick((ShortPlay(event.id, 10.0, 22.0, 25.0),), ShortLayout.BLURRED_BACKGROUND)


def video_of(matches: MatchRepository, match_id: int) -> int | None:
    return matches._connection.execute("SELECT video_id FROM matches WHERE id = %s", (match_id,)).fetchone()[0]


def match_of(matches: MatchRepository, video_id: int, match_id: int) -> Match:
    [match] = [each for each in matches._matches_of(video_id) if each.id == match_id]
    return match


def test_a_pick_is_saved_once_per_match_so_a_retry_never_chooses_another_one(matches, highlights):
    video_id, ids = video(matches)
    pick = short_pick(matches, highlights, ids[1])

    short = highlights.save_pick(ids[1], pick, SHORTS)
    again = highlights.save_pick(ids[1], ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS),
                                 SHORTS.model_copy(update={"enabled": True}))

    assert again == short == highlights.short_of(ids[1])
    assert short.match_id == ids[1]
    assert re.fullmatch(rf"v{video_id}-m{ids[1]}-[0-9a-f]{{8}}", short.key)
    assert (short.state, short.layout, short.skip_reason, short.attempts) == (
        ShortState.PENDING_RENDER, ShortLayout.BLURRED_BACKGROUND, None, 0)
    assert short.plays == pick.plays
    assert short.settings == SHORTS.model_dump(mode="json")
    assert highlights.short_of(ids[0]) is None


def test_each_match_of_a_video_gets_a_short_of_its_own(matches, highlights):
    _, ids = video(matches, count=3)

    shorts = [highlights.save_pick(match_id, short_pick(matches, highlights, match_id), SHORTS) for match_id in ids]

    assert [short.match_id for short in shorts] == ids
    assert len({short.key for short in shorts}) == 3
    assert [highlights.short_of(match_id) for match_id in ids] == shorts


def test_the_shorts_are_saved_on_their_own_connection_while_the_editor_holds_their_video(matches, highlights):
    video_id, ids = video(matches)
    picks = [short_pick(matches, highlights, match_id) for match_id in ids]
    # Fails instead of waiting forever if the claim's lock blocks a short's foreign key to its match.
    highlights._connection.execute("SET lock_timeout = '2s'")

    with matches.claim_next_video(VideoQueue.EDIT) as claimed:
        assert claimed.id == video_id
        shorts = [highlights.save_pick(match_id, pick, SHORTS) for match_id, pick in zip(ids, picks)]

    assert [short.state for short in shorts] == [ShortState.PENDING_RENDER] * 2


def test_a_match_without_a_short_keeps_the_reason(matches, highlights):
    _, ids = video(matches)

    short = highlights.save_pick(ids[0], ShortPick(skip_reason=SkipReason.UNDER_MIN_LENGTH), SHORTS)

    assert (short.state, short.layout, short.skip_reason, short.plays) == (
        ShortState.SKIPPED, None, SkipReason.UNDER_MIN_LENGTH, ())
    assert highlights.short_of(ids[1]) is None


def test_a_pick_needs_a_match_in_a_video(matches, highlights):
    video_id, ids = video(matches)
    matches.mark_match_failed(match_of(matches, video_id, ids[0]), "gone")
    pick = ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS)

    for match_id in (ids[0], 404):
        with pytest.raises(LookupError, match=rf"Match {match_id} does not exist or is in no video"):
            highlights.save_pick(match_id, pick, SHORTS)

    assert highlights.short_of(ids[0]) is None


def test_a_pick_of_another_match_s_goal_is_refused_and_saves_nothing(matches, highlights):
    _, ids = video(matches)
    render(matches, ids[0], goals=capture(goal(1)))

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        highlights.save_pick(ids[0], short_pick(matches, highlights, ids[1]), SHORTS)

    assert highlights.short_of(ids[0]) is None


def test_a_video_whose_matches_have_shorts_can_be_let_go_and_each_match_keeps_its_short(matches, highlights):
    video_id, ids = video(matches)
    shorts = [highlights.save_pick(match_id, short_pick(matches, highlights, match_id), SHORTS) for match_id in ids]
    matches.mark_match_failed(match_of(matches, video_id, ids[0]), "gone")

    matches.release_video(video_id)

    with pytest.raises(LookupError):
        matches.video_progress(video_id)
    assert [highlights.short_of(match_id) for match_id in ids] == shorts
    matches.create_video(TOM, [ids[1], *save(matches, replay())])
    assert highlights.save_pick(ids[1], ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS), SHORTS) == shorts[1]


def test_a_re_render_is_a_new_generation_that_leaves_a_finished_short_alone(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    matches._connection.execute(
        """
        UPDATE shorts SET state = 'ready', video_path = %s, package_path = %s, width = 1080, height = 1920, fps = 60,
                          duration_seconds = 30.5, size_bytes = 1000, metadata = '{}', metadata_version = 1
        WHERE id = %s
        """,
        (f"ready/{short.key}/short.mp4", f"ready/{short.key}", short.id),
    )
    [(old_token, _)] = event_rows(matches, ids[0])

    again = capture(goal(1, frame=320), goal(2))
    matches.mark_rendered(ids[0], [MatchPlayer("tom", "blue", pov=True)], again)

    assert event_rows(matches, ids[0]) == [(old_token, 1), (again.token, 1), (again.token, 2)]
    assert saved(highlights.match_goals(ids[0]).goals) == list(again.events)
    assert highlights.short_of(ids[0]) == replace(
        short, state=ShortState.READY, video_path=f"ready/{short.key}/short.mp4",
        media=ShortMedia(1080, 1920, 60.0, 30.5, 1000), metadata={})


def test_a_match_rendered_again_since_its_plays_were_picked_is_told_apart(matches, highlights):
    _, ids = video(matches)
    first, second = [highlights.save_pick(match_id, short_pick(matches, highlights, match_id), SHORTS)
                     for match_id in ids]
    assert (highlights.rendered_again(first.id), highlights.rendered_again(second.id)) == (False, False)

    matches.mark_rendered(ids[1], [MatchPlayer("tom", "blue", pov=True)], capture(goal(1)))

    assert (highlights.rendered_again(first.id), highlights.rendered_again(second.id)) == (False, True)


def test_a_claimed_short_is_skipped_by_another_job_and_rolled_back_if_the_job_fails(matches, highlights, database):
    _, (first, second) = video(matches)
    for match_id in (first, second):
        highlights.save_pick(match_id, ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS), SHORTS)
    highlights._connection.execute("UPDATE shorts SET state = 'pending_render', layout = 'blurred_background', "
                                   "skip_reason = NULL")

    with pytest.raises(RuntimeError), highlights.claim_next_short(ShortState.PENDING_RENDER) as short:
        assert short.match_id == first
        highlights._connection.execute("UPDATE shorts SET attempts = 1 WHERE id = %s", (short.id,))
        with HighlightRepository(**database) as other, other.claim_next_short(ShortState.PENDING_RENDER) as next_one:
            assert next_one.match_id == second
        raise RuntimeError

    assert highlights.short_of(first).attempts == 0
    with highlights.claim_next_short(ShortState.READY) as nothing:
        assert nothing is None


MEDIA = ShortMedia(1080, 1920, 60.0, 42.5, 12_345_678)


def test_a_rendered_short_keeps_its_file_and_counts_the_try_that_made_it(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    highlights.record_render_retry(short.id, "ffmpeg exited with code -9.")
    assert (highlights.short_of(ids[0]).attempts, highlights.short_of(ids[0]).error) == (
        1, "ffmpeg exited with code -9.")

    highlights.mark_short_rendered(short.id, f"rendered/{short.key}/short.mp4", MEDIA)

    rendered = highlights.short_of(ids[0])
    assert (rendered.state, rendered.attempts, rendered.error) == (ShortState.RENDERED, 2, None)
    assert matches._connection.execute(
        "SELECT video_path, width, height, fps, duration_seconds, size_bytes FROM shorts WHERE id = %s", (short.id,),
    ).fetchone() == (f"rendered/{short.key}/short.mp4", 1080, 1920, 60.0, 42.5, 12_345_678)


def test_a_short_that_cannot_be_rendered_keeps_why(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)

    highlights.mark_render_failed(short.id, "The short lasts 61.0 s.")

    failed = highlights.short_of(ids[0])
    assert (failed.state, failed.failed_stage, failed.error, failed.attempts) == (
        ShortState.FAILED, ShortStage.RENDER, "The short lasts 61.0 s.", 1)


def test_only_a_short_that_waits_to_be_rendered_changes_its_render(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    highlights.mark_short_rendered(short.id, f"rendered/{short.key}/short.mp4", MEDIA)
    skipped = highlights.save_pick(ids[1], ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS), SHORTS)

    for short_id in (short.id, skipped.id, 404):
        for change in (lambda: highlights.mark_short_rendered(short_id, "rendered/x/short.mp4", MEDIA),
                       lambda: highlights.mark_render_failed(short_id, "No."),
                       lambda: highlights.record_render_retry(short_id, "No.")):
            with pytest.raises(LookupError, match=rf"Short {short_id} does not exist or does not wait to be rendered"):
                change()

    assert highlights.short_of(ids[0]).state == ShortState.RENDERED


def rendered_short(matches: MatchRepository, highlights: HighlightRepository) -> Short:
    """The short of the first match of a new video, made of its first goal, rendered."""
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    highlights.mark_short_rendered(short.id, f"rendered/{short.key}/short.mp4", MEDIA)
    return highlights.short_of(ids[0])


TEXT = {"version": 2, "youtube": {"title": "Nadie vio venir este gol de tom", "description": "Así juega tom"}}


def test_a_rendered_short_keeps_its_file_and_saves_its_text_once(matches, highlights):
    short = rendered_short(matches, highlights)
    assert (short.video_path, short.media, short.metadata) == (f"rendered/{short.key}/short.mp4", MEDIA, None)

    highlights.save_short_metadata(short.id, TEXT, 2)

    assert highlights.short_of(short.match_id).metadata == TEXT
    assert matches._connection.execute("SELECT metadata_version FROM shorts WHERE id = %s",
                                       (short.id,)).fetchone() == (2,)
    with pytest.raises(LookupError, match=rf"Short {short.id} does not exist or does not wait for its text"):
        highlights.save_short_metadata(short.id, {"version": 2}, 2)
    assert highlights.short_of(short.match_id).metadata == TEXT


def test_a_short_is_ready_once_rendered_with_its_text_and_only_once(matches, highlights):
    short = rendered_short(matches, highlights)
    with pytest.raises(LookupError, match=rf"Short {short.id} does not exist or does not wait for its package"):
        highlights.mark_short_ready(short.id, f"ready/{short.key}", f"ready/{short.key}/short.mp4")
    highlights.save_short_metadata(short.id, TEXT, 2)

    highlights.mark_short_ready(short.id, f"ready/{short.key}", f"ready/{short.key}/short.mp4")

    ready = highlights.short_of(short.match_id)
    assert (ready.state, ready.video_path, ready.media, ready.metadata, ready.attempts) == (
        ShortState.READY, f"ready/{short.key}/short.mp4", MEDIA, TEXT, 1)
    assert matches._connection.execute("SELECT package_path FROM shorts WHERE id = %s",
                                       (short.id,)).fetchone() == (f"ready/{short.key}",)
    for change in (lambda: highlights.mark_short_ready(short.id, "ready/x", "ready/x/short.mp4"),
                   lambda: highlights.save_short_metadata(short.id, TEXT, 2),
                   lambda: highlights.mark_metadata_failed(short.id, "No.")):
        with pytest.raises(LookupError, match=rf"Short {short.id} does not exist or"):
            change()


def test_a_short_that_cannot_get_its_package_keeps_why_and_its_render_tries(matches, highlights):
    short = rendered_short(matches, highlights)
    _, other_ids = video(matches)
    pending = highlights.save_pick(other_ids[0], short_pick(matches, highlights, other_ids[0]), SHORTS)

    highlights.mark_metadata_failed(short.id, "Its file changed since it was rendered.")

    failed = highlights.short_of(short.match_id)
    assert (failed.state, failed.failed_stage, failed.error, failed.attempts) == (
        ShortState.FAILED, ShortStage.METADATA, "Its file changed since it was rendered.", 1)
    with pytest.raises(LookupError, match=rf"Short {pending.id} does not exist or is not rendered"):
        highlights.mark_metadata_failed(pending.id, "No.")


def test_a_rendered_short_is_claimed_whatever_became_of_its_video(matches, highlights):
    short = rendered_short(matches, highlights)
    matches.mark_video_failed(video_of(matches, short.match_id), "YouTube refused it.")

    with highlights.claim_next_short(ShortState.RENDERED) as claimed:
        assert claimed == short


def test_a_claim_by_id_takes_only_that_short_and_skips_it_while_another_job_holds_it(matches, highlights, database):
    first, second = rendered_short(matches, highlights), rendered_short(matches, highlights)

    with highlights.claim_next_short(ShortState.RENDERED, second.id) as claimed:
        assert claimed == second
        with HighlightRepository(**database) as other:
            with other.claim_next_short(ShortState.RENDERED, second.id) as held:
                assert held is None
            with other.claim_next_short(ShortState.RENDERED) as next_one:
                assert next_one == first
    with highlights.claim_next_short(ShortState.READY, second.id) as not_ready:
        assert not_ready is None


def test_a_short_s_sources_say_where_it_comes_from_and_its_match_s_video_while_it_has_one(matches, highlights):
    short = rendered_short(matches, highlights)
    video_id = video_of(matches, short.match_id)
    ballchasing_id = matches._connection.execute("SELECT ballchasing_id FROM matches WHERE id = %s",
                                                 (short.match_id,)).fetchone()[0]
    players = (MatchPlayer("tom", "blue", pov=True),)
    plays = tuple(SourcePlay(play, 1, 300) for play in short.plays)

    assert highlights.short_sources(short.id) == ShortSources(ballchasing_id, PLAYLIST, players, plays, video_id,
                                                              Player(TOM.name, TOM.platform, TOM.platform_id))

    matches.mark_match_failed(match_of(matches, video_id, short.match_id), "Its boost timeline is broken.")

    assert highlights.short_sources(short.id) == ShortSources(ballchasing_id, PLAYLIST, players, plays, None, None)
    with pytest.raises(LookupError, match="Short 404 does not exist"):
        highlights.short_sources(404)


def test_the_short_titles_are_only_those_of_the_shorts_text(matches, highlights):
    short = rendered_short(matches, highlights)
    rendered_short(matches, highlights)
    matches.set_metadata(video_of(matches, short.match_id), "El título del video", "Su descripción")
    assert highlights.short_titles() == set()

    highlights.save_short_metadata(short.id, TEXT, 2)

    assert highlights.short_titles() == {"Nadie vio venir este gol de tom"}


def test_the_shorts_only_editor_takes_a_video_waiting_for_its_edit_until_each_match_s_short_is_done(matches,
                                                                                                    highlights):
    video_id, ids = video(matches)
    render(matches, ids[0])
    assert matches.next_video(VideoQueue.SHORT) is None

    picks = [short_pick(matches, highlights, match_id) for match_id in ids]
    assert matches.next_video(VideoQueue.SHORT) == video_id
    first = highlights.save_pick(ids[0], picks[0], SHORTS)
    highlights.mark_short_rendered(first.id, f"rendered/{first.key}/short.mp4", MEDIA)
    assert matches.count_videos(VideoQueue.SHORT, [video_id]) == 1

    second = highlights.save_pick(ids[1], picks[1], SHORTS)
    assert matches.next_video(VideoQueue.SHORT) == video_id
    highlights.mark_render_failed(second.id, "The short lasts 61.0 s.")
    assert matches.next_video(VideoQueue.SHORT) is None
    assert matches.next_video(VideoQueue.EDIT) == video_id

    edited_video(matches)
    assert matches.next_video(VideoQueue.SHORT) is None


def test_two_editors_never_take_the_same_short(matches, highlights, database):
    first, second = (video(matches) for _ in range(2))
    for _, ids in (first, second):
        for match_id in ids:
            render(matches, match_id)
    highlights.save_pick(first[1][0], ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS), SHORTS)
    highlights._connection.execute("UPDATE shorts SET state = 'pending_render', layout = 'blurred_background', "
                                   "skip_reason = NULL")

    with matches.claim_next_video(VideoQueue.SHORT) as taken:
        with MatchRepository(**database) as other, other.claim_next_video(VideoQueue.SHORT) as next_one:
            assert (taken.id, next_one.id) == (first[0], second[0])
            with MatchRepository(**database) as third, third.claim_next_video(VideoQueue.EDIT) as nothing:
                assert nothing is None


@pytest.mark.parametrize("change", [
    "state = 'ready'",
    "state = 'processing'",
    "state = 'uploaded'",
    "state = 'failed'",
    "state = 'skipped'",
    "video_path = '../short.mp4'",
    "video_path = '/short.mp4'",
    "package_path = 'ready/../..'",
    "metadata = '{}'",
    "short_key = 'v1-abcdef12'",
])
def test_the_db_refuses_a_short_in_an_impossible_state(matches, highlights, change):
    _, ids = video(matches)
    highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)

    with pytest.raises(psycopg.errors.CheckViolation):
        matches._connection.execute(f"UPDATE shorts SET {change}")


def test_a_play_s_match_is_always_its_goal_s(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    matches._connection.execute("DELETE FROM short_plays")

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        matches._connection.execute(
            "INSERT INTO short_plays VALUES (%s, 1, %s, %s, 1.0, 2.0, 3.0)",
            (short.id, ids[1], short.plays[0].event_id),
        )


def test_a_play_s_match_is_always_its_short_s(matches, highlights):
    _, ids = video(matches)
    short = highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)
    render(matches, ids[1], goals=capture(goal(1)))
    other_goal = highlights.match_goals(ids[1]).goals[0]

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        matches._connection.execute(
            "INSERT INTO short_plays VALUES (%s, 2, %s, %s, 1.0, 2.0, 3.0)",
            (short.id, ids[1], other_goal.id),
        )


def table_columns(dsn: str, table: str) -> set[str]:
    with psycopg.connect(dsn) as connection:
        return {name for (name,) in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,)).fetchall()}


def test_the_shorts_migrations_roll_back_and_apply_again():
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        migrate(dsn, SHORT_UPLOADS_MIGRATION, down=True)
        migrate(dsn, ONE_SHORT_PER_MATCH_MIGRATION, down=True)
        assert {"video_id", "match_id"} & table_columns(dsn, "shorts") == {"video_id"}

        migrate(dsn, SHORTS_MIGRATION, down=True)
        with psycopg.connect(dsn) as connection:
            tables = {name for (name,) in connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'").fetchall()}
        assert tables == {"matches", "videos", "match_files", "video_files"}
        assert not {"render_token", "events_version", "goal_capture_problem"} & table_columns(dsn, "matches")

        migrate(dsn, SHORTS_MIGRATION, ONE_SHORT_PER_MATCH_MIGRATION, SHORT_UPLOADS_MIGRATION)
        assert {"video_id", "match_id"} & table_columns(dsn, "shorts") == {"match_id"}


def test_shorts_that_cannot_be_converted_stop_the_migration_either_way():
    with new_database() as dsn:
        migrate(dsn, *sorted(set(MIGRATIONS.glob("*.sql")) - {ONE_SHORT_PER_MATCH_MIGRATION, SHORT_UPLOADS_MIGRATION}))
        with psycopg.connect(dsn) as connection:
            video_id = connection.execute("INSERT INTO videos (player) VALUES ('{}') RETURNING id").fetchone()[0]
            connection.execute("INSERT INTO shorts (video_id, short_key, settings, state, skip_reason) "
                               "VALUES (%s, %s, '{}', 'skipped', 'no_eligible_goals')",
                               (video_id, f"v{video_id}-0a1b2c3d"))
        with pytest.raises(psycopg.errors.RaiseException, match="shorts holds shorts made one per video"):
            migrate(dsn, ONE_SHORT_PER_MATCH_MIGRATION)

        with psycopg.connect(dsn) as connection:
            connection.execute("DELETE FROM shorts")
        migrate(dsn, ONE_SHORT_PER_MATCH_MIGRATION)
        with psycopg.connect(dsn) as connection:
            match_id = connection.execute(
                "INSERT INTO matches (ballchasing_id, download_url, pro_players, status, video_id) "
                "VALUES (%s, 'https://example/replay', '[]', 'ready', %s) RETURNING id", (uuid4(), video_id),
            ).fetchone()[0]
            connection.execute("INSERT INTO shorts (match_id, short_key, settings, state, skip_reason) "
                               "VALUES (%s, %s, '{}', 'skipped', 'no_eligible_goals')",
                               (match_id, f"v{video_id}-m{match_id}-0a1b2c3d"))
        with pytest.raises(psycopg.errors.RaiseException, match="shorts holds shorts made one per match"):
            migrate(dsn, ONE_SHORT_PER_MATCH_MIGRATION, down=True)


def test_the_player_accounts_migration_keeps_the_matches_either_way():
    with new_database() as dsn:
        migrate(dsn, *sorted(set(MIGRATIONS.glob("*.sql")) - {PLAYER_ACCOUNTS_MIGRATION}))
        with psycopg.connect(dsn) as connection:
            connection.execute("INSERT INTO matches (ballchasing_id, download_url, pro_players) "
                               "VALUES (%s, 'https://example/replay', '[]')", (uuid4(),))

        migrate(dsn, PLAYER_ACCOUNTS_MIGRATION)
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT count(*), count(player_accounts) FROM matches").fetchone() == (1, 0)
        with psycopg.connect(dsn, autocommit=True) as connection:
            for accounts in ([], ["steam:1", None]):
                with pytest.raises(psycopg.errors.CheckViolation):
                    connection.execute("UPDATE matches SET player_accounts = %s::text[]", (accounts,))

        migrate(dsn, PLAYER_ACCOUNTS_MIGRATION, down=True)
        assert "player_accounts" not in table_columns(dsn, "matches")
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT count(*) FROM matches").fetchone() == (1,)


def ready_short(matches: MatchRepository, highlights: HighlightRepository, title: str) -> Short:
    short = rendered_short(matches, highlights)
    highlights.save_short_metadata(short.id, {"youtube": {"title": title}}, 2)
    highlights.mark_short_ready(short.id, f"ready/{short.key}", f"ready/{short.key}/short.mp4")
    return short


def test_the_next_short_is_the_one_a_job_would_claim_without_those_to_skip(matches, highlights):
    first, second = [rendered_short(matches, highlights) for _ in range(2)]

    for skip, expected in [((), first), ((first.id,), second)]:
        assert highlights.next_short(ShortQueue.PACKAGE, skip) == ShortProgress(expected.id, expected.key,
                                                                                 ShortState.RENDERED)
        with highlights.claim_next_short(ShortState.RENDERED, skip=skip) as claimed:
            assert claimed.id == expected.id
    assert highlights.next_short(ShortQueue.PACKAGE, (first.id, second.id)) is None
    assert [highlights.count_shorts(ShortQueue.PACKAGE, skip) for skip in ((), (first.id,))] == [2, 1]
    with highlights.claim_next_short(ShortState.RENDERED, first.id, skip=(first.id,)) as nothing:
        assert nothing is None


def test_the_progress_of_a_short_says_why_it_failed(matches, highlights):
    short = rendered_short(matches, highlights)
    highlights.mark_metadata_failed(short.id, "Its name is unknown.")

    assert highlights.short_progress(short.id) == ShortProgress(
        short.id, short.key, ShortState.FAILED, None, ShortStage.METADATA, "Its name is unknown.")
    with pytest.raises(LookupError, match="Short 404 does not exist"):
        highlights.short_progress(404)


def test_the_shorts_picked_after_one_can_come_with_earlier_ones(matches, highlights):
    assert highlights.last_short_id() == 0
    first, second = [rendered_short(matches, highlights) for _ in range(2)]
    last = highlights.last_short_id()
    third = rendered_short(matches, highlights)

    assert last == second.id
    assert [short.id for short in highlights.shorts_after(last)] == [third.id]
    assert [short.id for short in highlights.shorts_after(last, [first.id])] == [first.id, third.id]


def test_the_shorts_are_counted_by_state_with_their_reasons(matches, highlights):
    assert highlights.short_counts() == ShortCounts()

    rendered_short(matches, highlights)
    ready_short(matches, highlights, "Title")
    for number in range(2):
        short = ready_short(matches, highlights, "Title")
        highlights.start_upload(short.id, NOW + timedelta(days=number), "https://session")
        highlights.set_youtube_video(short.id, f"youtube{number}")
    highlights.mark_uploaded(short.id)
    highlights.mark_metadata_failed(rendered_short(matches, highlights).id, "No.")
    _, ids = video(matches, count=3)
    for match_id, reason in zip(ids, (SkipReason.NO_ELIGIBLE_GOALS, SkipReason.NO_ELIGIBLE_GOALS,
                                      SkipReason.UNDER_MIN_LENGTH)):
        highlights.save_pick(match_id, ShortPick(skip_reason=reason), SHORTS)

    assert highlights.short_counts() == ShortCounts(
        rendered=1, ready=1, processing=1, uploaded=1,
        skipped={SkipReason.NO_ELIGIBLE_GOALS: 2, SkipReason.UNDER_MIN_LENGTH: 1},
        failed={ShortStage.METADATA: 1})


@pytest.mark.parametrize(("status", "blocked"), [
    (VideoStatus.ASSEMBLING, 0), (VideoStatus.INCOMPLETE, 0), (VideoStatus.WAITING_FOR_USER, 0),
    (VideoStatus.EDITED, 1), (VideoStatus.UPLOADED, 1), (VideoStatus.CLEANED, 1), (VideoStatus.FAILED, 1),
])
def test_a_short_is_blocked_once_its_video_no_longer_goes_through_the_editor(matches, highlights, status, blocked):
    video_id, ids = video(matches)
    highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)

    matches.update_video_status(video_id, status)

    assert highlights.short_counts() == ShortCounts(pending=1 - blocked, blocked=blocked)


def test_a_short_whose_match_left_its_video_before_it_was_made_is_blocked(matches, highlights):
    video_id, ids = video(matches)
    highlights.save_pick(ids[0], short_pick(matches, highlights, ids[0]), SHORTS)

    matches.mark_match_failed(match_of(matches, video_id, ids[0]), "gone")

    assert highlights.short_counts() == ShortCounts(blocked=1)


def test_the_shorts_with_a_package_are_listed_newest_first_even_once_on_youtube(matches, highlights):
    shorts = [ready_short(matches, highlights, f"Title {number}") for number in range(3)]
    rendered_short(matches, highlights)
    highlights.start_upload(shorts[2].id, NOW, "https://session")
    highlights.set_youtube_video(shorts[2].id, "youtube")

    assert highlights.packaged_shorts(2) == [
        PackagedShort(shorts[2].key, "Title 2", f"ready/{shorts[2].key}"),
        PackagedShort(shorts[1].key, "Title 1", f"ready/{shorts[1].key}"),
    ]


SLOT = NOW + timedelta(days=1)


def upload_text(title: str) -> dict:
    return {"youtube": {"title": title, "description": f"{title}, described"}}


def upload_ready_short(matches: MatchRepository, highlights: HighlightRepository, title: str = "Title") -> Short:
    """A short with its package, whose video failed, so nothing holds its upload back."""
    short = rendered_short(matches, highlights)
    highlights.save_short_metadata(short.id, upload_text(title), 2)
    highlights.mark_short_ready(short.id, f"ready/{short.key}", f"ready/{short.key}/short.mp4")
    matches.mark_video_failed(video_of(matches, short.match_id), "refused")
    return short


@pytest.mark.parametrize(("status", "on_youtube", "waits"), [
    (VideoStatus.ASSEMBLING, False, False), (VideoStatus.INCOMPLETE, False, False),
    (VideoStatus.WAITING_FOR_USER, False, False), (VideoStatus.EDITED, False, False),
    (VideoStatus.EDITED, True, True), (VideoStatus.UPLOADED, True, True), (VideoStatus.CLEANED, True, True),
    (VideoStatus.FAILED, False, True),
])
def test_a_short_waits_for_its_upload_once_its_video_is_on_youtube_or_never_will_be(matches, highlights, status,
                                                                                    on_youtube, waits):
    short = ready_short(matches, highlights, "Title")
    video_id = video_of(matches, short.match_id)
    matches.update_video_status(video_id, status)
    if on_youtube:
        matches.mark_thumbnail_set(video_id)

    assert highlights.count_shorts(ShortQueue.UPLOAD) == waits
    assert (highlights.next_upload() is not None) == waits


def test_the_short_of_a_match_in_no_video_is_uploaded(matches, highlights):
    short = ready_short(matches, highlights, "Title")
    matches.mark_match_failed(match_of(matches, video_of(matches, short.match_id), short.match_id), "gone")

    assert highlights.next_short(ShortQueue.UPLOAD).id == short.id


def test_the_next_upload_is_the_one_already_started_then_the_oldest(matches, highlights):
    first, second, third = [upload_ready_short(matches, highlights, f"Title {number}") for number in range(3)]
    highlights.start_upload(second.id, SLOT, "https://session")

    assert highlights.next_upload() == PendingShortUpload(
        second.id, second.key, "Title 1", "Title 1, described", f"ready/{second.key}/short.mp4", SLOT,
        "https://session")
    assert highlights.next_upload([second.id]) == PendingShortUpload(
        first.id, first.key, "Title 0", "Title 0, described", f"ready/{first.key}/short.mp4")
    assert highlights.next_short(ShortQueue.UPLOAD, [second.id, first.id]).id == third.id
    assert highlights.count_shorts(ShortQueue.UPLOAD, [second.id]) == 2
    assert highlights.next_upload([first.id, second.id, third.id]) is None


def test_a_short_goes_from_ready_to_uploaded_and_keeps_its_slot_and_package(matches, highlights):
    short = upload_ready_short(matches, highlights)
    highlights.start_upload(short.id, SLOT, "https://session")
    assert highlights.taken_slots(NOW) == {SLOT}
    # The videos have slots of their own.
    assert matches.taken_slots(NOW) == set()
    highlights.reset_upload(short.id)
    assert highlights.taken_slots(NOW) == set()

    highlights.start_upload(short.id, SLOT, "https://session")
    highlights.set_youtube_video(short.id, "youtube")

    assert highlights.short_progress(short.id).state == ShortState.PROCESSING
    assert highlights.processing_uploads() == [ProcessingShort(short.id, short.key, "youtube")]
    assert highlights.next_upload() is None

    highlights.mark_uploaded(short.id)

    assert highlights.short_progress(short.id).state == ShortState.UPLOADED
    assert highlights.processing_uploads() == []
    assert highlights.taken_slots(NOW) == {SLOT}
    assert [each.key for each in highlights.packaged_shorts(5)] == [short.key]


@pytest.mark.parametrize("on_youtube", [False, True])
def test_a_short_whose_upload_failed_keeps_why_and_frees_its_slot(matches, highlights, on_youtube):
    short = upload_ready_short(matches, highlights)
    highlights.start_upload(short.id, SLOT, "https://session")
    if on_youtube:
        highlights.set_youtube_video(short.id, "youtube")

    highlights.mark_upload_failed(short.id, "rejected (duplicate)")

    assert highlights.short_progress(short.id) == ShortProgress(short.id, short.key, ShortState.FAILED, None,
                                                                ShortStage.UPLOAD, "rejected (duplicate)")
    assert highlights.taken_slots(NOW) == set()
    assert highlights.next_upload() is None


def test_a_short_only_takes_the_upload_steps_of_its_state(matches, highlights):
    rendered = rendered_short(matches, highlights)
    for change in (lambda: highlights.start_upload(rendered.id, SLOT, "https://session"),
                   lambda: highlights.reset_upload(rendered.id),
                   lambda: highlights.set_youtube_video(rendered.id, "youtube")):
        with pytest.raises(LookupError, match="does not wait for its upload"):
            change()
    with pytest.raises(LookupError, match="is not being processed by YouTube"):
        highlights.mark_uploaded(rendered.id)
    with pytest.raises(LookupError, match="is not being uploaded"):
        highlights.mark_upload_failed(rendered.id, "No.")


def test_two_shorts_never_share_a_slot(matches, highlights):
    first, second = [upload_ready_short(matches, highlights) for _ in range(2)]
    highlights.start_upload(first.id, SLOT, "https://session")

    with pytest.raises(psycopg.errors.UniqueViolation):
        highlights.start_upload(second.id, SLOT, "https://other")


def test_the_recent_uploads_are_those_of_videos_and_shorts_even_once_they_failed(matches, highlights):
    video_id, short, old = edited_video(matches), upload_ready_short(matches, highlights), edited_video(matches)
    before = datetime.now(timezone.utc) - timedelta(minutes=5)
    assert matches.recent_uploads(before) == []

    matches.set_youtube_video(video_id, "youtube1")
    highlights.start_upload(short.id, SLOT, "https://session")
    highlights.set_youtube_video(short.id, "youtube2")
    matches.set_youtube_video(old, "youtube3")
    matches._connection.execute("UPDATE videos SET uploaded_at = %s WHERE id = %s", (before, old))
    matches.mark_upload_failed(video_id, "rejected")
    highlights.mark_upload_failed(short.id, "rejected")

    recent = matches.recent_uploads(before)
    assert len(recent) == 2 and recent == sorted(recent)
    assert len(matches.recent_uploads(before - timedelta(seconds=1))) == 3


def test_the_uploads_migration_only_rolls_back_while_no_short_is_on_youtube():
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        with psycopg.connect(dsn) as connection:
            match_id = connection.execute(
                "INSERT INTO matches (ballchasing_id, download_url, pro_players) "
                "VALUES (%s, 'https://example/replay', '[]') RETURNING id", (uuid4(),)).fetchone()[0]
            connection.execute(
                """
                INSERT INTO shorts (match_id, short_key, settings, layout, state, failed_stage, error, video_path,
                                    package_path, width, height, fps, duration_seconds, size_bytes, metadata,
                                    metadata_version, youtube_video_id)
                VALUES (%s, %s, '{}', 'blurred_background', 'failed', 'upload', 'Deleted.', 'ready/a/short.mp4',
                        'ready/a', 1080, 1920, 60, 40, 1000, '{}', 2, 'youtube')
                """,
                (match_id, f"v1-m{match_id}-0a1b2c3d"))
        with pytest.raises(psycopg.errors.RaiseException, match="shorts that are on YouTube"):
            migrate(dsn, SHORT_UPLOADS_MIGRATION, down=True)

        with psycopg.connect(dsn) as connection:
            connection.execute("UPDATE shorts SET youtube_video_id = NULL")
        migrate(dsn, SHORT_UPLOADS_MIGRATION, down=True)
        assert "uploaded_at" not in table_columns(dsn, "shorts") | table_columns(dsn, "videos")
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT state, failed_stage, error FROM shorts").fetchall() == [
                ("ready", None, None)]
        migrate(dsn, SHORT_UPLOADS_MIGRATION)
