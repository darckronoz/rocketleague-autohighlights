from datetime import timedelta

import psycopg
import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchStatus
from autohighlights_common.videos import VideoStatus

from fakes import (
    DOWNLOADED,
    READY,
    RENDERED,
    SETTINGS,
    STAGE_OF,
    FakeJobs,
    FakeMatches,
    FakeUser,
    edited,
    exits,
    fails_match,
    fake_run,
    succeeds,
    takes_next,
    uploaded_to_youtube,
    video,
)
from popups import Answer, Buttons
from run_pipeline import PROCESSING_CHECK, scrape_step
from stages import (
    Note,
    Run,
    StageResult,
    check_processing,
    log_summary,
    recount_unprocessed,
    run_job,
    run_stage,
)
from steps import RunStopped, StepResult

DOWNLOAD = STAGE_OF["downloader"]
RENDER = STAGE_OF["renderer"]
EDIT = STAGE_OF["editor"]
UPLOAD = STAGE_OF["uploader"]


def stage_result(stage, jobs, log, waits=None, user=None, batch=None) -> StageResult:
    """What the stage did to the videos in `batch`, or to every video."""
    result = StageResult(stage)
    run_stage(stage, jobs.matches.videos.keys() if batch is None else batch, result, fake_run(log, jobs, waits, user))
    return result


def name(matches: FakeMatches, match_id: int, video_id: int = 1) -> str:
    """What the log calls a match."""
    return f"{matches.matches[match_id].ballchasing_id} of video {video_id} (P{video_id})"


def test_run_stage_takes_one_match_per_run_until_the_batch_is_done(log, caplog):
    matches = FakeMatches(video(DOWNLOADED, DOWNLOADED), video(DOWNLOADED))
    jobs = FakeJobs(matches)

    result = stage_result(RENDER, jobs, log, batch=[1])

    first, second = name(matches, 1), name(matches, 2)
    assert jobs.calls == ["renderer", "renderer"]
    assert matches.match_statuses() == [RENDERED, RENDERED, DOWNLOADED]
    assert (result.done, result.failed) == (2, [])
    assert caplog.messages == [
        f"Rendering match 1 of 2: {first}.",
        f"Rendered: {first}.",
        f"Rendering match 2 of 2: {second}.",
        f"Rendered: {second}.",
    ]


def test_run_stage_takes_one_video_per_run_once_every_match_of_it_is_rendered(log, caplog):
    matches = FakeMatches(video(RENDERED, DOWNLOADED), video(RENDERED, RENDERED, RENDERED))
    jobs = FakeJobs(matches)

    result = stage_result(EDIT, jobs, log)

    assert jobs.calls == ["editor"]
    assert matches.video_statuses() == [VideoStatus.ASSEMBLING, VideoStatus.EDITED]
    assert result.done_ids == [2]
    assert caplog.messages == ["Editing video 1 of 1: 2 (P2).", "Edited: 2 (P2)."]


def test_run_stage_goes_on_through_a_video_ahead_in_line_until_it_gets_to_the_batch_s(log, caplog):
    matches = FakeMatches(video(DOWNLOADED), video(DOWNLOADED), video(DOWNLOADED))
    jobs = FakeJobs(matches)

    stage_result(RENDER, jobs, log, batch=[2])

    assert matches.match_statuses() == [RENDERED, RENDERED, DOWNLOADED]


def test_run_stage_adds_to_what_the_stage_did_before(log, caplog):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(4)))
    jobs = FakeJobs(matches)
    run = fake_run(log, jobs)
    result = StageResult(RENDER)

    run_stage(RENDER, [1], result, run)
    run_stage(RENDER, [2, 3], result, run)

    assert jobs.calls == ["renderer"] * 3
    assert result.done_ids == [1, 2, 3]
    assert [message for message in caplog.messages if message.startswith("Rendering")] == [
        f"Rendering match 1 of 1: {name(matches, 1, 1)}.",
        f"Rendering match 1 of 2: {name(matches, 2, 2)}.",
        f"Rendering match 2 of 2: {name(matches, 3, 3)}.",
    ]


def test_run_result_adds_each_stage_once_in_the_order_they_start(log):
    run = fake_run(log, FakeJobs(FakeMatches()))

    render = run.result(RENDER)
    download = run.result(DOWNLOAD)

    assert run.result(RENDER) is render
    assert run.results == [render, download]
    assert (render.stage, download.stage) == (RENDER, DOWNLOAD)


def test_run_stage_runs_nothing_when_nothing_of_the_batch_waits(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, status=VideoStatus.CLEANED), video(READY)))

    result = stage_result(DOWNLOAD, jobs, log, batch=[1])

    assert jobs.calls == []
    assert result.done == 0


def test_run_stage_leaves_the_rest_of_a_video_that_lost_a_match_and_goes_on_with_the_next_video(log, caplog):
    matches = FakeMatches(video(READY, READY), video(READY))
    jobs = FakeJobs(matches, downloader=[fails_match("downloader", "The replay is gone.")])

    result = stage_result(DOWNLOAD, jobs, log)

    first = f"{matches.matches[1].ballchasing_id} of video 1 (P1)"
    assert jobs.calls == ["downloader", "downloader"]
    assert matches.match_statuses() == [MatchStatus.FAILED, READY, DOWNLOADED]
    assert matches.video_statuses() == [VideoStatus.INCOMPLETE, VideoStatus.ASSEMBLING]
    assert result.done == 1
    assert result.failed == [Note(first, "downloader", "The replay is gone.")]
    assert f"Failed: {first}: The replay is gone." in caplog.messages


def test_run_stage_counts_a_video_that_lost_a_match_in_the_editor_as_failed(log):
    matches = FakeMatches(video(RENDERED, RENDERED), video(RENDERED))
    jobs = FakeJobs(matches, editor=[fails_match("editor", "Edit failed: broken render.")])

    result = stage_result(EDIT, jobs, log)

    lost = f"It lost match {matches.matches[1].ballchasing_id}: Edit failed: broken render."
    assert result.done_ids == [2]
    assert result.failed == [Note("1 (P1)", "editor", lost)]


def test_run_stage_renders_the_same_match_again_after_a_failed_attempt_without_counting_it(log, caplog):
    matches = FakeMatches(video(DOWNLOADED))
    attempt_failed = takes_next("renderer", exit_code=1, render_attempts=1)
    jobs = FakeJobs(matches, renderer=[attempt_failed])

    result = stage_result(RENDER, jobs, log)

    assert jobs.calls == ["renderer", "renderer"]
    assert matches.match_statuses() == [RENDERED]
    assert result.done == 1
    assert f"Trying {name(matches, 1)} again: its render attempt 1 failed." in caplog.messages


CORRUPTED = "Render rejected: Rocket League reports the replay file as corrupted."
RENDER_REJECTED = fails_match("renderer", CORRUPTED)
SEE_ERRORS = "Something other than the matches may be at fault: see each one's error in the summary."


def test_run_stage_ends_the_render_stage_once_the_renderer_failed_2_matches_in_a_row(log, caplog):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(3)))
    jobs = FakeJobs(matches, renderer=[RENDER_REJECTED, RENDER_REJECTED])
    run = fake_run(log, jobs)
    result = StageResult(RENDER)

    run_stage(RENDER, run.open_matches().videos.keys(), result, run)

    halted = f"the renderer failed 2 matches in a row. {SEE_ERRORS}"
    assert jobs.calls == ["renderer", "renderer"]
    assert matches.match_statuses() == [MatchStatus.FAILED, MatchStatus.FAILED, MatchStatus.DOWNLOADED]
    assert run.halted == halted
    assert caplog.messages[-1] == f"The renderer stage ends here, and the run stops once the batch is done: {halted}"


def test_run_stage_ends_the_render_stage_once_the_renderer_failed_3_matches_in_the_run(log):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(6)))
    renders = [RENDER_REJECTED, succeeds("renderer"), RENDER_REJECTED, succeeds("renderer"), RENDER_REJECTED]
    run = fake_run(log, FakeJobs(matches, renderer=renders))

    run_stage(RENDER, run.open_matches().videos.keys(), StageResult(RENDER), run)

    assert matches.match_statuses()[-1] == MatchStatus.DOWNLOADED
    assert run.halted == f"the renderer failed 3 matches in this run. {SEE_ERRORS}"


def test_run_stage_ends_the_render_stage_at_the_failure_limits_the_run_settings_say(log):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(5)))
    renders = [RENDER_REJECTED, RENDER_REJECTED, succeeds("renderer"), RENDER_REJECTED]
    limits = {"render_failures_in_a_row": 3, "render_failures_in_run": 3}
    run = fake_run(log, FakeJobs(matches, renderer=renders), settings=SETTINGS.run.model_copy(update=limits))

    run_stage(RENDER, run.open_matches().videos.keys(), StageResult(RENDER), run)

    assert matches.match_statuses()[-1] == MatchStatus.DOWNLOADED
    assert run.halted == f"the renderer failed 3 matches in this run. {SEE_ERRORS}"


def test_run_stage_counts_the_failures_in_a_row_across_its_calls_and_a_match_done_starts_them_over(log):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(4)))
    renders = [RENDER_REJECTED, succeeds("renderer"), RENDER_REJECTED, RENDER_REJECTED]
    run = fake_run(log, FakeJobs(matches, renderer=renders))
    result = StageResult(RENDER)

    run_stage(RENDER, [1, 2], result, run)
    assert (result.failed_in_a_row, run.halted) == (0, None)

    run_stage(RENDER, [3], result, run)
    assert (result.failed_in_a_row, run.halted) == (1, None)

    run_stage(RENDER, [4], result, run)
    assert run.halted == f"the renderer failed 2 matches in a row. {SEE_ERRORS}"


def test_run_stage_does_not_count_the_render_attempts_the_renderer_tries_again(log):
    matches = FakeMatches(*(video(DOWNLOADED) for _ in range(3)))
    attempts = [takes_next("renderer", exit_code=1, render_attempts=attempt) for attempt in (1, 2)]
    jobs = FakeJobs(matches, renderer=[*attempts, RENDER_REJECTED, RENDER_REJECTED])
    run = fake_run(log, jobs)

    run_stage(RENDER, run.open_matches().videos.keys(), StageResult(RENDER), run)

    assert jobs.calls == ["renderer"] * 4
    assert run.halted == f"the renderer failed 2 matches in a row. {SEE_ERRORS}"


def test_run_stage_goes_on_failing_matches_in_a_stage_without_a_failure_limit(log):
    matches = FakeMatches(*(video(READY) for _ in range(4)))
    gone = takes_next("downloader", exit_code=1, status=MatchStatus.FAILED, error="The replay is gone.")
    run = fake_run(log, FakeJobs(matches, downloader=[gone] * 4))

    run_stage(DOWNLOAD, run.open_matches().videos.keys(), StageResult(DOWNLOAD), run)

    assert matches.match_statuses() == [MatchStatus.FAILED] * 4
    assert run.halted is None


@pytest.mark.parametrize("exit_code", [1, 0])
def test_run_stage_stops_the_run_when_a_job_leaves_its_match_as_it_was(log, exit_code):
    matches = FakeMatches(video(DOWNLOADED), video(DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[succeeds("renderer"), exits(exit_code)])
    result = StageResult(RENDER)

    with pytest.raises(RunStopped) as stopped:
        run_stage(RENDER, [1, 2], result, fake_run(log, jobs))

    assert str(stopped.value) == (f"renderer exited with code {exit_code} and match {name(matches, 2, 2)} is "
                                  "still downloaded. It printed nothing.")
    assert jobs.calls == ["renderer", "renderer"]
    assert result.done == 1


def test_run_stage_counts_a_match_done_even_when_its_job_exits_with_an_error(log):
    matches = FakeMatches(edited(titled=True))
    # The uploader exits with an error when YouTube could not process an earlier video, after uploading this one.
    jobs = FakeJobs(matches, uploader=[takes_next("uploader", exit_code=1, thumbnail_set=True)])

    result = stage_result(UPLOAD, jobs, log)

    assert (result.done, result.failed) == (1, [])


def test_run_stage_stops_the_run_when_the_db_cannot_be_read(log):
    def unreachable():
        raise psycopg.OperationalError("connection refused")

    with pytest.raises(RunStopped, match=r"^DB error: connection refused$"):
        run_stage(DOWNLOAD, [1], StageResult(DOWNLOAD), Run(log, unreachable, FakeJobs(FakeMatches())))


def test_run_stage_stops_the_run_when_a_job_cannot_start(log):
    def missing(step, log):
        raise FileNotFoundError("no such file")

    with pytest.raises(RunStopped, match=r"^could not run docker: no such file$"):
        run_stage(DOWNLOAD, [1], StageResult(DOWNLOAD), Run(log, FakeMatches(video(READY)), missing))


def test_run_stage_tries_the_same_match_again_after_a_temporary_failure(log, caplog):
    matches = FakeMatches(video(READY), video(READY))
    timeout = exits(JobExit.TEMPORARY, "Request to ballchasing failed: timed out")
    jobs = FakeJobs(matches, downloader=[timeout, timeout])
    waits = []

    result = stage_result(DOWNLOAD, jobs, log, waits, batch=[1])

    assert jobs.calls == ["downloader"] * 3
    assert waits == [30, 60]
    assert matches.match_statuses() == [MatchStatus.DOWNLOADED, MatchStatus.READY]
    assert result.done == 1
    assert ("Trying the downloader again in 30 s (retry 1 of 3): it failed with a temporary error: Request to "
            "ballchasing failed: timed out") in caplog.messages
    assert f"Downloaded: {name(matches, 1)}." in caplog.messages


def test_run_stage_counts_the_retries_of_each_match_on_their_own(log):
    matches = FakeMatches(video(READY), video(READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.TEMPORARY), succeeds("downloader"), exits(JobExit.TEMPORARY)])
    waits = []

    stage_result(DOWNLOAD, jobs, log, waits)

    assert waits == [30, 30]
    assert matches.match_statuses() == [MatchStatus.DOWNLOADED, MatchStatus.DOWNLOADED]


def test_run_stage_stops_the_run_once_the_retries_are_used_up(log):
    matches = FakeMatches(video(READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.TEMPORARY, "ballchasing API error: 503")] * 4)
    waits = []

    with pytest.raises(RunStopped, match=r"^downloader failed with a temporary error 4 times in a row: "
                                         r"ballchasing API error: 503$"):
        stage_result(DOWNLOAD, jobs, log, waits)

    assert waits == [30, 60, 120]
    assert matches.match_statuses() == [MatchStatus.READY]


def test_run_stage_waits_as_long_and_retries_as_often_as_the_run_settings_say(log):
    matches = FakeMatches(video(READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.TEMPORARY, "ballchasing API error: 503")] * 2)
    waits = []
    run = fake_run(log, jobs, waits, settings=SETTINGS.run.model_copy(update={"retry_waits_seconds": [5]}))

    with pytest.raises(RunStopped, match=r"^downloader failed with a temporary error 2 times in a row: "):
        run_stage(DOWNLOAD, run.open_matches().videos.keys(), StageResult(DOWNLOAD), run)

    assert waits == [5]


def test_run_stage_stops_at_the_first_temporary_error_without_retry_waits(log):
    jobs = FakeJobs(FakeMatches(video(READY)), downloader=[exits(JobExit.TEMPORARY, "timed out")])
    waits = []
    run = fake_run(log, jobs, waits, settings=SETTINGS.run.model_copy(update={"retry_waits_seconds": []}))

    with pytest.raises(RunStopped, match=r"^downloader failed with a temporary error 1 time in a row: timed out$"):
        run_stage(DOWNLOAD, run.open_matches().videos.keys(), StageResult(DOWNLOAD), run)

    assert waits == []


def test_run_stage_stops_the_run_with_the_jobs_last_line(log):
    matches = FakeMatches(video(READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.SETUP, "ballchasing API error: 401 Unauthorized")])

    with pytest.raises(RunStopped) as stopped:
        stage_result(DOWNLOAD, jobs, log)

    assert str(stopped.value) == (f"downloader exited with code 78 and match {name(matches, 1)} is "
                                  "still ready: ballchasing API error: 401 Unauthorized")
    assert jobs.calls == ["downloader"]


LOST_FOCUS = "Rocket League lost the focus. Bring it to the front."


def test_run_stage_renders_the_match_again_when_the_user_fixed_what_the_renderer_needs(log, caplog):
    matches = FakeMatches(video(DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[exits(JobExit.NEEDS_USER, LOST_FOCUS)])
    user = FakeUser(Answer.TRY_AGAIN)

    result = stage_result(RENDER, jobs, log, user=user)

    rendered = name(matches, 1)
    assert jobs.calls == ["renderer", "renderer"]
    assert matches.match_statuses() == [MatchStatus.RENDERED]
    assert result.done == 1
    [(question, buttons)] = user.questions
    assert question.startswith(f"The renderer needs you for match {rendered}:\n\n{LOST_FOCUS}\n\n")
    assert buttons == Buttons.CANCEL_TRY_CONTINUE
    assert user.timeouts == [timedelta(minutes=5)]
    assert f"Trying {rendered} again, as you chose." in caplog.messages


def test_run_stage_waits_for_the_user_as_long_as_the_run_settings_say(log):
    jobs = FakeJobs(FakeMatches(video(DOWNLOADED)), renderer=[exits(JobExit.NEEDS_USER, LOST_FOCUS)])
    user = FakeUser()
    run = fake_run(log, jobs, user=user, settings=SETTINGS.run.model_copy(update={"answer_timeout_minutes": 2}))

    run_stage(RENDER, run.open_matches().videos.keys(), StageResult(RENDER), run)

    assert user.timeouts == [timedelta(minutes=2)]
    assert "Without an answer within 2 min, it works as Continue." in user.questions[0][0]


def test_run_stage_asks_again_each_time_the_renderer_needs_the_user(log):
    matches = FakeMatches(video(DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[exits(JobExit.NEEDS_USER, LOST_FOCUS)] * 3)
    user = FakeUser(Answer.TRY_AGAIN, Answer.TRY_AGAIN, Answer.TRY_AGAIN)

    stage_result(RENDER, jobs, log, user=user)

    assert jobs.calls == ["renderer"] * 4
    assert len(user.questions) == 3
    assert matches.match_statuses() == [MatchStatus.RENDERED]


@pytest.mark.parametrize(("answer", "why"), [(Answer.CONTINUE, "you chose"), (None, "nobody answered within 5 min")])
def test_run_stage_sets_the_whole_video_aside_and_ends_when_the_user_goes_on_or_does_not_answer(log, caplog, answer, why):
    matches = FakeMatches(video(DOWNLOADED, DOWNLOADED), video(DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[exits(JobExit.NEEDS_USER, LOST_FOCUS)])
    run = fake_run(log, jobs, user=FakeUser(answer))
    result = StageResult(RENDER)

    run_stage(RENDER, run.open_matches().videos.keys(), result, run)

    assert jobs.calls == ["renderer"]
    assert matches.video_statuses() == [VideoStatus.WAITING_FOR_USER, VideoStatus.ASSEMBLING]
    assert matches.match_statuses() == [DOWNLOADED] * 3
    assert matches.waiting_for_user()[0].reason == LOST_FOCUS
    assert result.waiting == [Note("video 1 (P1)", "renderer", LOST_FOCUS)]
    assert result.done == 0
    assert (f"Waiting for you: video 1 (P1), as {why}. The renderer stage ends here: the other matches wait for the "
            "next run.") in caplog.messages
    assert run.notices == [f"Video 1 (P1) waits for you: {LOST_FOCUS} The next run asks you about it."]


def test_run_stage_stops_the_run_when_the_user_cancels(log):
    matches = FakeMatches(video(DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[exits(JobExit.NEEDS_USER, LOST_FOCUS)])

    with pytest.raises(RunStopped) as stopped:
        stage_result(RENDER, jobs, log, user=FakeUser(Answer.CANCEL))

    assert str(stopped.value) == (f"you chose to stop it when the renderer needed you for match "
                                  f"{name(matches, 1)}: {LOST_FOCUS}")
    assert matches.match_statuses() == [MatchStatus.DOWNLOADED]


QUOTA = "YouTube API error: 403 quotaExceeded: Quota exceeded. The project's daily API quota resets at midnight."


def test_run_stage_pauses_uploads_and_ends_when_youtube_takes_no_more(log, caplog):
    matches = FakeMatches(edited(titled=True), edited(titled=True))
    jobs = FakeJobs(matches, uploader=[succeeds("uploader"), exits(JobExit.YOUTUBE_LIMIT, QUOTA)])
    run = fake_run(log, jobs)
    result = StageResult(UPLOAD)

    run_stage(UPLOAD, run.open_matches().videos.keys(), result, run)

    assert jobs.calls == ["uploader", "uploader"]
    assert [row.thumbnail_set for row in matches.videos.values()] == [True, False]
    assert result.done == 1
    assert run.uploads_paused == QUOTA
    assert run.notices == [f"Uploads paused: {QUOTA} The next run uploads the videos left."]
    assert f"Uploads paused for this run: {QUOTA} The videos stay edited, and the next run uploads them." in (
        caplog.messages)


def test_run_job_runs_a_job_again_after_a_temporary_failure(log):
    jobs = FakeJobs(FakeMatches(), scraper=[exits(JobExit.TEMPORARY), exits(0, "Found:    the replays of 5 videos.")])
    waits = []

    result = run_job(scrape_step(5), fake_run(log, jobs, waits))

    assert result == StepResult(0, "Found:    the replays of 5 videos.")
    assert jobs.calls == ["scraper", "scraper"]
    assert waits == [30]


def test_run_job_returns_any_other_failure_without_trying_again(log):
    jobs = FakeJobs(FakeMatches(), scraper=[exits(JobExit.SETUP, "Check the token.")])

    assert run_job(scrape_step(5), fake_run(log, jobs)) == StepResult(78, "Check the token.")
    assert jobs.calls == ["scraper"]


def test_check_processing_runs_the_uploader_when_videos_wait_on_youtube_and_none_waits_to_upload(log):
    matches = FakeMatches(uploaded_to_youtube())
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == ["uploader"]


def test_check_processing_runs_nothing_when_no_video_waits_on_youtube(log):
    matches = FakeMatches(video(RENDERED, status=VideoStatus.UPLOADED))
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == []


def test_check_processing_runs_nothing_when_a_video_waits_to_be_uploaded_as_the_uploader_would_upload_it(log):
    matches = FakeMatches(
        uploaded_to_youtube(),
        edited(titled=True),
    )
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == []


def test_check_processing_stops_the_run_when_the_uploader_fails_without_changing_any_video(log):
    matches = FakeMatches(uploaded_to_youtube())

    jobs = FakeJobs(matches, uploader=[exits(JobExit.SETUP, "YouTube sign-in failed.")])

    with pytest.raises(RunStopped, match=r"^uploader exited with code 78: YouTube sign-in failed\.$"):
        check_processing(PROCESSING_CHECK, fake_run(log, jobs))


def test_check_processing_tries_again_after_a_temporary_failure(log):
    matches = FakeMatches(uploaded_to_youtube())
    jobs = FakeJobs(matches, uploader=[exits(JobExit.TEMPORARY, "Request to YouTube failed: timed out")])
    waits = []

    check_processing(PROCESSING_CHECK, fake_run(log, jobs, waits))

    assert jobs.calls == ["uploader", "uploader"]
    assert waits == [30]


def test_check_processing_pauses_uploads_when_youtube_takes_no_more(log):
    matches = FakeMatches(uploaded_to_youtube())
    run = fake_run(log, FakeJobs(matches, uploader=[exits(JobExit.YOUTUBE_LIMIT, QUOTA)]))

    check_processing(PROCESSING_CHECK, run)

    assert run.uploads_paused == QUOTA


def test_check_processing_goes_on_when_the_uploader_failed_a_video_that_youtube_could_not_process(log):
    matches = FakeMatches(uploaded_to_youtube())

    def youtube_rejected(fake: FakeMatches) -> StepResult:
        fake.change_video(1, status=VideoStatus.FAILED, error="YouTube reports the video as rejected (duplicate)")
        return StepResult(1)

    check_processing(PROCESSING_CHECK, fake_run(log, FakeJobs(matches, uploader=[youtube_rejected])))

    assert matches.video_statuses() == [VideoStatus.FAILED]


REJECTED = "YouTube reports the video as rejected (duplicate)"


def test_recount_unprocessed_moves_each_video_youtube_could_not_process_to_the_failed_ones(log, caplog):
    matches = FakeMatches(
        uploaded_to_youtube(),
        video(RENDERED, status=VideoStatus.FAILED, titled=True, thumbnail_set=True, error=REJECTED),
        video(RENDERED, status=VideoStatus.UPLOADED, titled=True, thumbnail_set=True),
    )
    uploads = StageResult(UPLOAD, [1, 2, 3])

    recount_unprocessed(uploads, fake_run(log, FakeJobs(matches)))

    assert uploads.done_ids == [1, 3]
    assert uploads.failed == [Note("2 (P2)", "uploader", REJECTED)]
    assert caplog.messages == [f"Failed: 2 (P2): {REJECTED}. Another video takes its place."]


def test_recount_unprocessed_changes_nothing_when_youtube_failed_no_video(log, caplog):
    matches = FakeMatches(video(RENDERED, status=VideoStatus.UPLOADED, titled=True, thumbnail_set=True))
    uploads = StageResult(UPLOAD, [1])

    recount_unprocessed(uploads, fake_run(log, FakeJobs(matches)))

    assert (uploads.done_ids, uploads.failed) == ([1], [])
    assert caplog.messages == []


THUMBNAIL_REFUSED = "YouTube refused the thumbnail 3 times, so the video goes public with one YouTube picks."


def test_run_stage_tells_about_a_video_done_with_a_warning(log, caplog):
    matches = FakeMatches(edited(titled=True))
    jobs = FakeJobs(matches, uploader=[takes_next("uploader", thumbnail_set=True, warning=THUMBNAIL_REFUSED)])
    run = fake_run(log, jobs)
    result = StageResult(UPLOAD)

    run_stage(UPLOAD, run.open_matches().videos.keys(), result, run)

    assert result.done == 1
    assert result.warned == [Note("video 1 (P1)", "uploader", THUMBNAIL_REFUSED)]
    assert f"Warning for video 1 (P1): {THUMBNAIL_REFUSED}" in caplog.messages
    assert run.notices == [f"Warning for video 1 (P1): {THUMBNAIL_REFUSED}"]


def summary(log, *results: StageResult, uploads_paused: str | None = None) -> None:
    run = fake_run(log, FakeJobs(FakeMatches()))
    run.results.extend(results)
    run.uploads_paused = uploads_paused
    log_summary(run)


def test_log_summary_lists_each_stage_then_each_failed_match_or_video(log, caplog):
    download, render, edit = StageResult(DOWNLOAD, [1, 2]), StageResult(RENDER, [1]), StageResult(EDIT, [1])
    render.failed.append(Note("0b5e of video 2 (P2)", "renderer", "Render rejected: the player is not in the replay."))

    summary(log, download, render, edit)

    assert caplog.messages == [
        "Summary:",
        "  Downloaded: 2 matches.",
        "  Rendered: 1 match, 1 failed.",
        "  Edited: 1 video.",
        "  Failed in the renderer: 0b5e of video 2 (P2): Render rejected: the player is not in the replay.",
    ]


def test_log_summary_lists_the_videos_waiting_for_the_user_the_warnings_and_why_uploads_were_paused(log, caplog):
    render, upload = StageResult(RENDER, [1]), StageResult(UPLOAD, [2])
    render.waiting.append(Note("video 1 (P1)", "renderer", LOST_FOCUS))
    upload.warned.append(Note("video 2 (P2)", "uploader", THUMBNAIL_REFUSED))

    summary(log, render, upload, uploads_paused=QUOTA)

    assert caplog.messages == [
        "Summary:",
        "  Rendered: 1 match, 1 video waiting for you.",
        "  Uploaded: 1 video.",
        f"  Waiting for you: video 1 (P1): {LOST_FOCUS}",
        f"  Warning for video 2 (P2): {THUMBNAIL_REFUSED}",
        f"  Uploads paused: {QUOTA}",
    ]


def test_log_summary_says_why_uploads_were_paused_before_any_stage_started(log, caplog):
    summary(log, uploads_paused=QUOTA)

    assert caplog.messages == ["Summary:", f"  Uploads paused: {QUOTA}"]


def test_log_summary_logs_nothing_before_any_stage_started(log, caplog):
    summary(log)

    assert caplog.messages == []
