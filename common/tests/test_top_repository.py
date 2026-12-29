"""The tops on a real Postgres (see conftest.py)."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from autohighlights_common.highlights import GoalScore, ReplayEvent, ReplayPlayer, ShotSurface
from autohighlights_common.repository import MatchRepository
from autohighlights_common.tops import (
    ClipView,
    FinishedTop,
    ProcessingTop,
    Top,
    TopClip,
    TopCounts,
    TopProgress,
    TopRepository,
    TopStep,
    TopUpload,
)
from autohighlights_common.videos import VideoStatus

from builders import DSN, MIGRATIONS, POTATO, TOM, capture, goal, migrate, new_database, render, table_columns, video

TOPS_MIGRATION = MIGRATIONS / "20261226230000_add_tops.sql"
TOP_CLIPS_MIGRATION = MIGRATIONS / "20261226235500_add_top_clips.sql"
TOP_EDIT_MIGRATION = MIGRATIONS / "20261227000000_add_top_edit.sql"
TOP_METADATA_MIGRATION = MIGRATIONS / "20261228000000_add_top_metadata.sql"
TOP_CLIP_HIT_MIGRATION = MIGRATIONS / "20261229000000_add_top_clip_hit.sql"
TOP_UPLOAD_MIGRATION = MIGRATIONS / "20261230000000_add_top_upload.sql"
SLOT = datetime(2027, 1, 10, 17, tzinfo=UTC)
LISTED = (TOM, POTATO)
UNLISTED = ReplayPlayer("Steam|9|0", "stranger", "orange", "steam", "9", "")

pytestmark = pytest.mark.skipif(not DSN, reason="REPOSITORY_TEST_DSN is not set")


@pytest.fixture
def tops(database, matches) -> Iterator[TopRepository]:
    with TopRepository(**database) as repository:
        yield repository


def scored(order: int, points: int = 1, height: float = 100.0, **changes) -> ReplayEvent:
    return goal(order, seconds_to_end=-40.0, score=GoalScore(ShotSurface.AIR, height, 0, points), **changes)


def by_stranger(order: int, points: int = 1) -> ReplayEvent:
    return scored(order, points, scorer_name="stranger", scorer_team="orange", scorer=UNLISTED,
                  by_recorded_player=False)


def put_on_youtube(matches: MatchRepository, video_id: int) -> None:
    matches.update_video_status(video_id, VideoStatus.EDITED)
    matches.set_youtube_video(video_id, uuid4().hex)
    matches.mark_thumbnail_set(video_id)


def uploaded(matches: MatchRepository, *goals: ReplayEvent) -> tuple[int, int]:
    """A video YouTube has, of one match with `goals`: the video's ID and the match's."""
    video_id, (match_id,) = video(matches, count=1)
    assert render(matches, match_id, goals=capture(*goals)) is None
    put_on_youtube(matches, video_id)
    return video_id, match_id


def make(tops: TopRepository, top: Top) -> None:
    """Give the top its video, title, description and thumbnail."""
    tops.mark_edited(top.id, f"top-{top.id}.mp4", {goal.event.id: 0.0 for goal in top.goals})
    tops.set_metadata(top.id, "Top", "0:00 Zen", f"top-{top.id}.png")


def finish(tops: TopRepository, top: Top, publish_at: datetime = SLOT, thumbnail: bool = True) -> None:
    """Put the top on YouTube."""
    make(tops, top)
    tops.start_upload(top.id, publish_at, "https://session")
    tops.set_youtube_video(top.id, f"youtube{top.id}")
    if thumbnail:
        tops.mark_thumbnail_set(top.id)


def numbered(count: int, **changes) -> list[ReplayEvent]:
    """Goals from the best one, number 1."""
    return [scored(order, height=1000.0 - order, **changes) for order in range(1, count + 1)]


def orders(top: Top) -> tuple[list[int], list[int]]:
    """The number each goal of the top has in its match, for those with a place and for the replacements."""
    return [each.event.order for each in top.goals], [each.event.order for each in top.replacements]


def test_a_top_is_due_from_20_goals(matches, tops):
    uploaded(matches, *numbered(19))
    assert (tops.count_usable_goals(), tops.next_top(20, 20, LISTED)) == (19, None)

    _, match_id = uploaded(matches, scored(1, points=2))

    assert tops.count_usable_goals() == 20
    top = tops.next_top(20, 20, LISTED)
    assert (top.number, top.goal_count, len(top.goals), top.replacements) == (1, 20, 20, ())
    assert top.complete and top.goals[0].match_id == match_id
    assert tops.count_usable_goals() == 0


def test_players_not_listed_only_fill_the_places_left(matches, tops):
    uploaded(matches, by_stranger(1, points=2), by_stranger(2, points=5), scored(3), scored(4, points=2))

    top = tops.next_top(3, 3, LISTED)

    assert orders(top) == ([4, 3, 2], [1])
    assert [each.popularity for each in top.goals] == [1, 1, None]


def test_the_goals_without_points_or_of_an_earlier_render_never_count(matches, tops):
    _, match_id = uploaded(matches, goal(1), goal(2, score_problem="The cars log is missing."), scored(3))
    assert tops.count_usable_goals() == 1

    render(matches, match_id, goals=capture(goal(1), goal(2), goal(3)))
    assert tops.count_usable_goals() == 0

    render(matches, match_id, goals=capture(problem="The frames log ends too soon."))
    assert tops.count_usable_goals() == 0


def test_the_goals_count_once_youtube_has_their_video_unless_it_fails(matches, tops):
    video_id, (match_id,) = video(matches, count=1)
    render(matches, match_id, goals=capture(scored(1)))
    counts = [tops.count_usable_goals()]
    for step in (
        lambda: matches.update_video_status(video_id, VideoStatus.EDITED),
        lambda: matches.set_youtube_video(video_id, "youtube"),
        lambda: matches.mark_thumbnail_set(video_id),
        lambda: matches.mark_uploaded(video_id),
        lambda: matches.update_video_status(video_id, VideoStatus.CLEANED),
        lambda: matches.mark_video_failed(video_id, "rejected"),
    ):
        step()
        counts.append(tops.count_usable_goals())

    assert counts == [0, 0, 0, 1, 1, 1, 0]


def test_a_retry_never_changes_the_pick(matches, tops):
    uploaded(matches, by_stranger(1), *(scored(order) for order in (2, 3, 4)))
    top = tops.next_top(3, 3, LISTED)

    uploaded(matches, scored(1, points=9))

    assert tops.next_top(1, 1, ()) == tops.next_top(3, 3, LISTED) == tops.unfinished_top() == top
    assert tops.count_usable_goals() == 1


def test_a_dropped_goal_s_place_goes_to_the_next_one(matches, tops):
    uploaded(matches, *numbered(5))
    top = tops.next_top(3, 3, LISTED)
    assert orders(top) == ([1, 2, 3], [4, 5])

    tops.drop_goal(top.id, top.goals[1].event.id, "Its replay is gone.")

    assert orders(tops.next_top(3, 3, LISTED)) == ([1, 3, 4], [5])
    with pytest.raises(LookupError):
        tops.drop_goal(top.id, top.goals[1].event.id, "Again.")
    with pytest.raises(LookupError):
        tops.drop_goal(top.id + 1, top.goals[0].event.id, "Another top.")


def test_every_goal_of_a_match_whose_replay_is_gone_is_dropped(matches, tops):
    _, gone = uploaded(matches, *numbered(3))
    _, kept = uploaded(matches, *numbered(3))
    top = tops.next_top(2, 2, LISTED)

    assert tops.drop_match_goals(top.id, gone, "Its replay is gone.") == 3

    assert {each.match_id for each in (*tops.next_top(2, 2, LISTED).goals, *tops.next_top(2, 2, LISTED).replacements)} == {
        kept}
    assert tops.drop_match_goals(top.id, gone, "Again.") == 0


def test_a_goal_says_where_its_replay_is(matches, tops):
    _, match_id = uploaded(matches, *numbered(1))
    replay_id, url = matches._connection.execute("SELECT ballchasing_id, download_url FROM matches").fetchone()

    goal = tops.next_top(1, 1, LISTED).goals[0]

    assert (goal.match_id, goal.ballchasing_id, goal.download_url) == (match_id, replay_id, url)


PLAYER_CLIP = TopClip("a.mp4", "a.boost.csv", -30.5, -3.4, -0.5)
REPLAY_CLIP = TopClip("b.mp4", None, -10.3, -6.3, -0.5)


def test_the_clips_of_a_goal_are_kept_by_view_and_change_nothing_else(matches, tops):
    uploaded(matches, *numbered(3))
    top = tops.next_top(2, 2, LISTED)
    rows = [matches._connection.execute(f"SELECT * FROM {table}").fetchall() for table in ("matches", "videos")]
    first, second = (each.event.id for each in top.goals)
    tops.save_clip(first, ClipView.PLAYER, PLAYER_CLIP)
    tops.save_clip(first, ClipView.REPLAY, replace(REPLAY_CLIP, video="old.mp4"))
    tops.save_clip(first, ClipView.REPLAY, REPLAY_CLIP)
    tops.save_clip(second, ClipView.REPLAY, REPLAY_CLIP)
    assert [tops.add_render_attempt(second), tops.add_render_attempt(second)] == [1, 2]
    tops.drop_goal(top.id, second, "It never played.")

    assert tops.clips(top.id) == {(first, ClipView.PLAYER): PLAYER_CLIP, (first, ClipView.REPLAY): REPLAY_CLIP,
                                  (second, ClipView.REPLAY): REPLAY_CLIP}
    assert tops.clips(top.id + 1) == {}
    assert rows == [matches._connection.execute(f"SELECT * FROM {table}").fetchall() for table in ("matches", "videos")]
    with pytest.raises(LookupError):
        tops.add_render_attempt(first + 1000)


@pytest.mark.parametrize("view, clip", [
    (ClipView.PLAYER, replace(PLAYER_CLIP, boost=None)), (ClipView.REPLAY, replace(REPLAY_CLIP, boost="b.csv")),
    (ClipView.REPLAY, replace(REPLAY_CLIP, video="../b.mp4")), (ClipView.REPLAY, replace(REPLAY_CLIP, stop_to_end=0.1)),
    (ClipView.REPLAY, replace(REPLAY_CLIP, start_to_end=-6)), (ClipView.REPLAY, replace(REPLAY_CLIP, goal_to_end=-0.5)),
])
def test_the_db_refuses_a_clip_that_cant_be_shown(matches, tops, view, clip):
    uploaded(matches, *numbered(1))
    goal = tops.next_top(1, 1, LISTED).goals[0]

    with pytest.raises(psycopg.errors.CheckViolation, match="top_clips_"):
        tops.save_clip(goal.event.id, view, clip)


def test_a_top_without_replacements_takes_only_the_goals_it_needs_from_newer_videos(matches, tops):
    uploaded(matches, *numbered(3))
    top = tops.next_top(3, 3, LISTED)
    tops.drop_goal(top.id, top.goals[0].event.id, "Its replay is gone.")

    short = tops.next_top(3, 3, LISTED)
    assert (orders(short), short.missing, short.complete) == (([2, 3], []), 1, False)

    _, newer = uploaded(matches, scored(7), scored(8, points=4), scored(9, points=2))
    filled = tops.next_top(3, 3, LISTED)

    assert (orders(filled), filled.id, filled.complete) == (([8, 2, 3], []), top.id, True)
    assert filled.goals[0].match_id == newer
    assert tops.count_usable_goals() == 2


def test_the_next_top_waits_for_the_upload_and_never_takes_the_goals_left_out(matches, tops):
    uploaded(matches, *numbered(5))
    first = tops.next_top(3, 3, LISTED)
    _, newer = uploaded(matches, *numbered(3))
    assert tops.next_top(3, 3, LISTED) == first

    finish(tops, first)
    second = tops.next_top(3, 3, LISTED)

    assert (first.number, second.number) == (1, 2)
    assert {each.match_id for each in second.goals} == {newer} and second.replacements == ()
    with pytest.raises(LookupError):
        tops.set_youtube_video(first.id, "again")
    with pytest.raises(LookupError):
        tops.drop_goal(first.id, first.goals[0].event.id, "Too late.")


def test_a_match_rendered_again_never_brings_back_its_goals(matches, tops):
    _, match_id = uploaded(matches, *numbered(3))
    top = tops.next_top(2, 2, LISTED)

    render(matches, match_id, goals=capture(*numbered(4)))

    assert tops.count_usable_goals() == 1
    assert tops.next_top(2, 2, LISTED) == top


def test_an_unfinished_top_deleted_by_hand_gives_its_goals_and_its_number_back(matches, tops):
    uploaded(matches, *numbered(3))
    tops.next_top(3, 3, LISTED)

    matches._connection.execute("DELETE FROM tops WHERE uploaded_at IS NULL")

    assert tops.count_usable_goals() == 3
    assert tops.next_top(3, 3, LISTED).number == 1


def test_two_processes_that_pick_at_once_make_one_top(matches, tops, database):
    uploaded(matches, *numbered(5))
    with TopRepository(**database) as other, ThreadPoolExecutor(1) as pool:
        with tops._connection.transaction():
            picked = tops.next_top(3, 3, LISTED)
            waiting = pool.submit(other.next_top, 3, 3, LISTED)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=0.5)
        assert waiting.result(timeout=10) == picked


def test_the_db_takes_one_unfinished_top_and_each_goal_once(matches, tops):
    uploaded(matches, *numbered(1))
    top = tops.next_top(1, 1, LISTED)

    with pytest.raises(psycopg.errors.UniqueViolation, match="tops_unfinished_key"):
        matches._connection.execute("INSERT INTO tops (number, goal_count) VALUES (2, 1)")
    finish(tops, top)
    with pytest.raises(psycopg.errors.UniqueViolation, match="top_goals_pkey"):
        matches._connection.execute(
            "WITH next AS (INSERT INTO tops (number, goal_count) VALUES (2, 1) RETURNING id) "
            "INSERT INTO top_goals (top_id, event_id) SELECT id, %s FROM next", (top.goals[0].event.id,))


def test_the_tops_migration_only_rolls_back_while_no_top_is_on_youtube():
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        with psycopg.connect(dsn) as connection:
            connection.execute("INSERT INTO tops (number, goal_count) VALUES (1, 20)")
        migrate(dsn, TOP_UPLOAD_MIGRATION, down=True)
        with psycopg.connect(dsn) as connection:
            connection.execute("UPDATE tops SET uploaded_at = now()")
        migrate(dsn, TOP_CLIPS_MIGRATION, down=True)
        assert "render_attempts" not in table_columns(dsn, "top_goals")
        with pytest.raises(psycopg.errors.RaiseException, match="tops that are on YouTube"):
            migrate(dsn, TOPS_MIGRATION, down=True)

        with psycopg.connect(dsn) as connection:
            connection.execute("UPDATE tops SET uploaded_at = NULL")
        migrate(dsn, TOPS_MIGRATION, down=True)
        assert not table_columns(dsn, "tops") | table_columns(dsn, "top_goals")
        migrate(dsn, TOPS_MIGRATION, TOP_CLIPS_MIGRATION)
        assert "render_attempts" in table_columns(dsn, "top_goals") and table_columns(dsn, "top_clips")


def test_a_goal_comes_with_its_match_s_players_and_the_one_it_recorded(matches, tops):
    uploaded(matches, scored(1))

    goal = tops.next_top(1, 1, LISTED).goals[0]

    assert [(player.name, player.pov) for player in goal.players] == [("tom", True)]
    assert goal.recorded.account == TOM.account


def test_an_edit_saves_the_video_and_the_starts_in_place_of_the_earlier_ones(matches, tops):
    uploaded(matches, *numbered(3))
    top = tops.next_top(2, 2, LISTED)
    first, second = (goal.event.id for goal in top.goals)
    tops.mark_edited(top.id, "old.mp4", {second: 0.0, first: 30.5})
    edited = tops.unfinished_top()
    assert edited.edited and edited.video == "old.mp4"
    assert [goal.start_seconds for goal in edited.goals] == [30.5, 0.0]

    tops.drop_goal(top.id, first, "Its replay is gone.")
    changed = tops.unfinished_top()
    assert changed.complete and not changed.edited

    third = changed.goals[1].event.id
    tops.mark_edited(top.id, "new.mp4", {third: 0.0, second: 12.25})
    assert [goal.start_seconds for goal in tops.unfinished_top().goals] == [12.25, 0.0]
    assert tops.unfinished_top().video == "new.mp4"


def test_an_edit_that_is_not_of_the_unfinished_top_saves_nothing(matches, tops):
    uploaded(matches, *numbered(2))
    top = tops.next_top(2, 2, LISTED)
    goal = top.goals[0].event.id

    with pytest.raises(LookupError, match="Goal 99"):
        tops.mark_edited(top.id, "top.mp4", {goal: 0.0, 99: 5.0})
    assert tops.unfinished_top() == top

    finish(tops, top)
    with pytest.raises(LookupError, match="already uploaded"):
        tops.mark_edited(top.id, "top.mp4", {goal: 0.0})


def test_the_scorer_s_clip_keeps_their_last_hit_until_it_is_recorded_again(matches, tops):
    uploaded(matches, scored(1))
    top = tops.next_top(1, 1, LISTED)
    key = top.goals[0].event.id, ClipView.PLAYER
    clip = TopClip("player.mp4", "player.boost.csv", -18.0, -3.0, -0.1, -4.25)

    tops.save_clip(*key, clip)
    assert tops.clips(top.id) == {key: clip}

    without_hit = replace(clip, hit_to_end=None)
    tops.save_clip(*key, without_hit)
    assert tops.clips(top.id) == {key: without_hit}


@pytest.mark.parametrize("view, boost, hit", [
    (ClipView.REPLAY, None, -4.0), (ClipView.PLAYER, "player.boost.csv", -2.9),
    (ClipView.PLAYER, "player.boost.csv", float("-inf")), (ClipView.PLAYER, "player.boost.csv", float("nan")),
])
def test_the_db_refuses_a_hit_of_a_replay_or_that_is_not_before_the_goal(matches, tops, view, boost, hit):
    uploaded(matches, scored(1))
    goal = tops.next_top(1, 1, LISTED).goals[0].event.id

    with pytest.raises(psycopg.errors.CheckViolation):
        tops.save_clip(goal, view, TopClip("clip.mp4", boost, -18.0, -3.0, -0.1, hit))


def test_a_forgotten_clip_leaves_the_goal_s_other_one(matches, tops):
    uploaded(matches, scored(1))
    top = tops.next_top(1, 1, LISTED)
    goal = top.goals[0].event.id
    replay = TopClip("replay.mp4", None, -10.0, -6.0, -0.3)
    tops.save_clip(goal, ClipView.PLAYER, TopClip("player.mp4", "player.boost.csv", -30.0, -3.0, -0.1))
    tops.save_clip(goal, ClipView.REPLAY, replay)

    tops.forget_clip(goal, ClipView.PLAYER)

    assert tops.clips(top.id) == {(goal, ClipView.REPLAY): replay}


def metadata_of(top: Top) -> tuple[str | None, str | None, str | None]:
    return top.title, top.description, top.thumbnail


def test_a_top_keeps_its_title_description_and_thumbnail_until_it_is_edited_again(matches, tops):
    uploaded(matches, *numbered(1))
    top = tops.next_top(1, 1, LISTED)
    goal = top.goals[0].event.id
    with pytest.raises(LookupError, match="has no video"):
        tops.set_metadata(top.id, "Top #1", "0:00 Zen", "top-1.png")
    tops.mark_edited(top.id, "top-1.mp4", {goal: 0.0})
    assert metadata_of(tops.unfinished_top()) == (None, None, None)

    tops.set_metadata(top.id, "Top #1", "0:00 Zen", "top-1.png")
    assert metadata_of(tops.unfinished_top()) == ("Top #1", "0:00 Zen", "top-1.png")

    tops.mark_edited(top.id, "top-1.mp4", {goal: 0.0})
    assert metadata_of(tops.unfinished_top()) == (None, None, None)

    finish(tops, top)
    with pytest.raises(LookupError, match="already uploaded"):
        tops.set_metadata(top.id, "Top #1", "0:00 Zen", "top-1.png")


@pytest.mark.parametrize("title, description, thumbnail", [
    ("x" * 101, "0:00 Zen", "top.png"), (" ", "0:00 Zen", "top.png"), ("<Top>", "0:00 Zen", "top.png"),
    ("Top", "ñ" * 2501, "top.png"), ("Top", "0:00 <Zen>", "top.png"), ("Top", "0:00 Zen", "a/top.png"),
    ("Top", None, "top.png"),
])
def test_the_db_refuses_a_top_s_metadata_youtube_would_refuse_or_half_of_it(matches, tops, title, description,
                                                                            thumbnail):
    uploaded(matches, *numbered(1))
    top = tops.next_top(1, 1, LISTED)
    tops.mark_edited(top.id, "top.mp4", {top.goals[0].event.id: 0.0})

    with pytest.raises(psycopg.errors.CheckViolation):
        tops.set_metadata(top.id, title, description, thumbnail)


def test_the_metadata_migration_rolls_back():
    columns = {"title", "description", "thumbnail"}
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        migrate(dsn, TOP_METADATA_MIGRATION, down=True)
        assert not columns & table_columns(dsn, "tops")
        migrate(dsn, TOP_METADATA_MIGRATION)
        assert columns <= table_columns(dsn, "tops")


def test_the_edit_migration_rolls_back():
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        migrate(dsn, TOP_METADATA_MIGRATION, down=True)
        migrate(dsn, TOP_EDIT_MIGRATION, down=True)
        assert "video" not in table_columns(dsn, "tops") and "start_seconds" not in table_columns(dsn, "top_goals")
        migrate(dsn, TOP_EDIT_MIGRATION)
        assert "video" in table_columns(dsn, "tops") and "start_seconds" in table_columns(dsn, "top_goals")


def test_the_hit_migration_keeps_the_clips_both_ways(database, matches, tops):
    uploaded(matches, scored(1))
    top = tops.next_top(1, 1, LISTED)
    clip = TopClip("player.mp4", "player.boost.csv", -18.0, -3.0, -0.1, -4.25)
    key = top.goals[0].event.id, ClipView.PLAYER
    tops.save_clip(*key, clip)
    dsn = make_conninfo(**database)

    migrate(dsn, TOP_CLIP_HIT_MIGRATION, down=True)
    assert "hit_to_end" not in table_columns(dsn, "top_clips")
    migrate(dsn, TOP_CLIP_HIT_MIGRATION)

    assert tops.clips(top.id) == {key: replace(clip, hit_to_end=None)}


def test_a_top_is_due_once_there_are_enough_goals_to_pick_from(matches, tops):
    uploaded(matches, *numbered(4))
    assert tops.progress(5) is None and tops.next_top(2, 5, LISTED) is None

    uploaded(matches, scored(1))

    assert tops.progress(5) == TopProgress(1, TopStep.RECORD)
    top = tops.next_top(2, 5, LISTED)
    assert (len(top.goals), len(top.replacements)) == (2, 3)


def record(tops: TopRepository, top: Top) -> None:
    for goal in top.goals:
        tops.save_clip(goal.event.id, ClipView.PLAYER, PLAYER_CLIP)
        tops.save_clip(goal.event.id, ClipView.REPLAY, REPLAY_CLIP)


def test_the_progress_follows_a_top_from_its_clips_to_youtube(matches, tops):
    uploaded(matches, *numbered(3))
    top = tops.next_top(2, 3, LISTED)
    picked = TopProgress(1, TopStep.RECORD, top.id, missing_clips=4)
    assert tops.progress(3) == picked

    tops.add_render_attempt(top.goals[0].event.id)
    assert tops.progress(3) == replace(picked, failed_tries=1)
    assert tops.unfinished_top().goals[0].render_attempts == 1
    record(tops, top)
    recorded = TopProgress(1, TopStep.EDIT, top.id, failed_tries=1)
    assert tops.progress(3) == recorded
    tops.mark_edited(top.id, "top.mp4", {goal.event.id: 0.0 for goal in top.goals})
    assert tops.progress(3) == replace(recorded, step=TopStep.METADATA)
    tops.set_metadata(top.id, "Top", "0:00 Zen", "top.png")
    assert tops.progress(3) == replace(recorded, step=TopStep.UPLOAD)

    tops.forget_metadata(top.id)
    assert tops.progress(3) == replace(recorded, step=TopStep.METADATA) and tops.next_upload() is None
    finish(tops, top, thumbnail=False)
    assert tops.progress(3) == TopProgress(1, TopStep.UPLOAD, top.id, on_youtube=True)
    tops.mark_thumbnail_set(top.id)
    assert tops.progress(3) is None


def test_a_top_that_lost_a_goal_goes_back_to_the_recorder_only_if_another_waits(matches, tops):
    uploaded(matches, *numbered(2))
    top = tops.next_top(2, 2, LISTED)
    record(tops, top)
    make(tops, top)
    tops.drop_goal(top.id, top.goals[0].event.id, "Its replay is gone.")
    assert tops.progress(80) is None and tops.next_upload() is None

    uploaded(matches, scored(1))

    assert tops.progress(80) == TopProgress(1, TopStep.RECORD, top.id, dropped=1)


def test_an_upload_keeps_its_session_until_youtube_has_the_top_or_it_is_edited_again(matches, tops):
    uploaded(matches, *numbered(1))
    top = tops.next_top(1, 1, LISTED)
    assert tops.next_upload() is None
    make(tops, top)
    waiting = TopUpload(top.id, 1, "Top", "0:00 Zen", f"top-{top.id}.mp4", f"top-{top.id}.png")
    assert tops.next_upload() == waiting and waiting.label == "top 1"

    tops.start_upload(top.id, SLOT, "https://session")
    assert tops.next_upload() == replace(waiting, publish_at=SLOT, session_uri="https://session")
    tops.reset_upload(top.id)
    assert tops.next_upload() == waiting
    tops.start_upload(top.id, SLOT, "https://session")
    make(tops, top)
    assert tops.next_upload() == waiting

    finish(tops, top, thumbnail=False)
    assert tops.next_upload() == replace(waiting, publish_at=SLOT, youtube_id=f"youtube{top.id}")
    tops.skip_thumbnail(top.id, "refused")
    assert tops.next_upload() is None and tops.warning_of(top.id) == "refused"
    with pytest.raises(LookupError):
        tops.start_upload(top.id, SLOT, "https://session")


def test_the_tops_and_the_videos_share_the_slots_and_the_uploads_of_a_day(matches, tops):
    video_id, _ = uploaded(matches, *numbered(1))
    matches.start_upload(video_id, SLOT, "https://session")
    top = tops.next_top(1, 1, LISTED)
    finish(tops, top, SLOT + timedelta(days=1))

    both = {SLOT, SLOT + timedelta(days=1)}
    assert matches.taken_slots(SLOT) == tops.taken_slots(SLOT) == both
    assert matches.taken_slots(SLOT + timedelta(hours=1)) == {SLOT + timedelta(days=1)}
    assert len(matches.recent_uploads(datetime.now(UTC) - timedelta(hours=1))) == 2


def test_a_top_is_cleaned_once_youtube_is_done_with_it_and_its_goals_stay_used(matches, tops):
    uploaded(matches, *numbered(3))
    top = tops.next_top(1, 3, LISTED)
    record(tops, top)
    finish(tops, top)
    assert tops.processing_uploads() == [ProcessingTop(top.id, 1, f"youtube{top.id}")]
    assert tops.top_counts() == TopCounts(0, 1, 0, 0)
    with tops.claim_finished() as finished:
        assert finished is None

    tops.mark_uploaded(top.id)

    assert tops.processing_uploads() == [] and tops.upload_errors([top.id]) == {}
    with tops.claim_finished() as finished:
        assert replace(finished, clips=tuple(sorted(finished.clips))) == FinishedTop(
            top.id, 1, False, ("a.boost.csv", "a.mp4", "b.mp4"), f"top-{top.id}.mp4", f"top-{top.id}.png")
        tops.mark_cleaned(top.id)
    with tops.claim_finished() as finished:
        assert finished is None
    assert tops.top_counts() == TopCounts(0, 0, 1, 0)


def test_a_top_youtube_could_not_process_is_told_cleaned_and_never_made_again(matches, tops):
    uploaded(matches, *numbered(1))
    top = tops.next_top(1, 1, LISTED)
    finish(tops, top)

    assert tops.taken_slots(SLOT) == {SLOT}
    tops.mark_upload_failed(top.id, "rejected")

    assert tops.taken_slots(SLOT) == set()
    assert tops.upload_errors([top.id, 99]) == {top.id: (1, "rejected")}
    assert tops.top_counts() == TopCounts(0, 0, 0, 1) and tops.progress(1) is None
    assert tops.processing_uploads() == []
    with tops.claim_finished() as finished:
        assert finished.failed
    uploaded(matches, *numbered(1))
    assert tops.progress(1).number == 2


def test_the_upload_migration_rolls_back_unless_a_top_is_on_youtube():
    columns = {"publish_at", "upload_session_uri", "youtube_video_id", "thumbnail_set", "warning", "processed_at",
               "error", "cleaned_at"}
    with new_database() as dsn:
        migrate(dsn, *sorted(MIGRATIONS.glob("*.sql")))
        with psycopg.connect(dsn) as connection:
            connection.execute("INSERT INTO tops (number, goal_count) VALUES (1, 20)")
        migrate(dsn, TOP_UPLOAD_MIGRATION, down=True)
        assert not columns & table_columns(dsn, "tops")
        migrate(dsn, TOP_UPLOAD_MIGRATION)
        assert columns <= table_columns(dsn, "tops")
        with psycopg.connect(dsn) as connection:
            connection.execute("UPDATE tops SET video = 'a', title = 'a', description = 'a', thumbnail = 'a', "
                               "uploaded_at = now(), youtube_video_id = 'a', publish_at = now()")
        with pytest.raises(psycopg.errors.RaiseException, match="tops that are on YouTube"):
            migrate(dsn, TOP_UPLOAD_MIGRATION, down=True)
