"""The repository on a real Postgres. Skipped unless REPOSITORY_TEST_DSN says how to reach a server, such as a
throwaway container (see README.md). The tests make a database of their own there and drop it at the end."""

import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from autohighlights_common.matches import (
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
from autohighlights_common.videos import VideoQueue, VideoStatus

DSN = os.getenv("REPOSITORY_TEST_DSN")
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
SEASON, PLAYLIST = 24, "ranked-doubles"
TOM = ProPlayer("tom", "steam", "1", "blue", on_winning_team=True)
POTATO = ProPlayer("Potato", "steam", "2", "orange")

pytestmark = pytest.mark.skipif(not DSN, reason="REPOSITORY_TEST_DSN is not set")


@pytest.fixture(scope="module")
def database() -> Iterator[dict]:
    """A new database with every migration applied, as connection settings."""
    name = f"autohighlights_test_{uuid4().hex}"
    with psycopg.connect(DSN, autocommit=True) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn = make_conninfo(DSN, dbname=name)
            with psycopg.connect(dsn) as connection:
                for migration in sorted(MIGRATIONS.glob("*.sql")):
                    up = migration.read_text(encoding="utf-8").split("-- migrate:down")[0]
                    connection.execute(up)
            settings = conninfo_to_dict(dsn)
            yield {"host": settings["host"], "port": int(settings.get("port", 5432)), "dbname": name,
                   "user": settings["user"], "password": settings["password"]}
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def matches(database) -> Iterator[MatchRepository]:
    with MatchRepository(**database) as repository:
        repository._connection.execute("TRUNCATE matches, videos, match_files, video_files, replay_events, shorts, "
                                       "short_plays RESTART IDENTITY")
        yield repository


def replay(*pros: ProPlayer, hours_ago: float = 1, seconds: int = 300, game: str | None = None,
           season: int = SEASON, playlist: str = PLAYLIST) -> Replay:
    replay_id = str(uuid4())
    return Replay(replay_id, f"https://example/{replay_id}", pros or (TOM,), playlist, season,
                  NOW - timedelta(hours=hours_ago), seconds, game or replay_id)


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


def render(matches: MatchRepository, match_id: int, score: int = 0) -> None:
    matches.mark_downloaded(match_id, stats(score))
    matches.mark_rendered(match_id, [MatchPlayer("tom", "blue", pov=True)])


def edited_video(matches: MatchRepository) -> int:
    video_id, ids = video(matches)
    for match_id in ids:
        render(matches, match_id)
    matches.update_video_status(video_id, VideoStatus.EDITED)
    return video_id


def test_a_replay_is_saved_once_and_waits_for_a_video(matches):
    new = replay(TOM, POTATO, seconds=345)

    assert matches.save_replay(new)
    assert not matches.save_replay(new)

    [saved] = matches.unused_replays(SEASON, PLAYLIST)
    assert (str(saved.ballchasing_id), saved.pro_players, saved.played_at, saved.duration_seconds) == (
        new.ballchasing_id, (TOM, POTATO), new.played_at, 345)
    assert matches.count_unused_replays() == 1


def test_unused_replays_are_those_of_the_season_and_playlist_newest_first(matches):
    old, new = save(matches, replay(hours_ago=30), replay(hours_ago=2))
    save(matches, replay(season=SEASON - 1), replay(playlist="ranked-standard"))

    assert [saved.match_id for saved in matches.unused_replays(SEASON, PLAYLIST)] == [new, old]


def test_a_game_uploaded_twice_counts_once_and_not_at_all_once_a_video_uses_it(matches):
    first, _, other = save(matches, replay(game="same"), replay(game="same"), replay())
    assert {saved.match_id for saved in matches.unused_replays(SEASON, PLAYLIST)} == {first, other}

    matches.create_video(TOM, [first])

    assert [saved.match_id for saved in matches.unused_replays(SEASON, PLAYLIST)] == [other]


def test_the_other_replay_of_a_game_can_be_used_when_the_first_one_fails(matches):
    first, second = save(matches, replay(game="same"), replay(game="same"))
    matches.create_video(TOM, [first])
    with matches.claim_next(MatchStatus.READY) as match:
        matches.mark_match_failed(match, "gone")

    assert [saved.match_id for saved in matches.unused_replays(SEASON, PLAYLIST)] == [second]


def test_a_match_scraped_before_the_details_were_stored_gets_them_and_keeps_its_video(matches):
    """So the other replay of a game that already has a video is never used."""
    tracked, copy = replay(game="same"), replay(game="same")
    video_id = matches.create_video(TOM, save(matches, tracked))
    matches._connection.execute("UPDATE matches SET duration_seconds = NULL, rocket_league_id = NULL")
    save(matches, copy)
    assert len(matches.unused_replays(SEASON, PLAYLIST)) == 1

    assert not matches.save_replay(tracked)

    assert matches.unused_replays(SEASON, PLAYLIST) == []
    assert matches.videos_in_progress() == [video_id]


def test_create_video_makes_its_matches_ready_for_the_player(matches):
    ids = save(matches, replay(TOM, POTATO), replay(POTATO))

    video_id = matches.create_video(POTATO, ids)

    assert matches.video_progress(video_id).player == Player("Potato", "steam", "2")
    assert matches.video_progress(video_id).label == f"{video_id} (Potato)"
    with matches.claim_next(MatchStatus.READY) as match:
        assert (match.id, match.video_id, match.player) == (ids[0], video_id, POTATO)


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
    assert [saved.match_id for saved in incomplete.replays] == [kept]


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

    assert [saved.match_id for saved in matches.unused_replays(SEASON, PLAYLIST)] == [kept]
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
    assert matches.video_titles() == {"Title"}
    assert matches.video_progress(video_id).warning == "From the settings"

    matches.mark_video_failed(video_id, "refused")

    assert matches.taken_slots(NOW) == set()
    assert matches.next_upload() is None
    assert matches.unused_replays(SEASON, PLAYLIST) == []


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
