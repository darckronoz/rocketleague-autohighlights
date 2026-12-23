import copy

import psycopg

from autohighlights_common.highlights import ShortStage, ShortState, SkipReason
from autohighlights_common.jobs import JobExit
from autohighlights_common.videos import VideoStatus

from fakes import (
    DOWNLOADED,
    EXAMPLE_SETTINGS,
    RENDERED,
    SETTINGS,
    FakeJobs,
    FakeMatches,
    FakeShorts,
    edited,
    exits,
    fails_match,
    fake_run,
    takes_next,
    uploaded_to_youtube,
    video,
)
from run_pipeline import PROCESSING_CHECK, failures, run_batches, run_pipeline, videos_made
from shorts import package_shorts, summarize_shorts, upload_shorts
from stages import Run, check_processing
from steps import StepResult

PENDING, MADE, PACKAGED, ON_YOUTUBE, FAILED = (ShortState.PENDING_RENDER, ShortState.RENDERED, ShortState.READY,
                                               ShortState.PROCESSING, ShortState.FAILED)
PACKAGE, UPLOAD = "shorts_metadata", "shorts_upload"
RETRIES = len(SETTINGS.run.retry_waits)


def batches(log, jobs: FakeJobs, videos: int = 1, batch_size: int = 5, shorts_enabled: bool = True) -> Run:
    run = fake_run(log, jobs, shorts_enabled=shorts_enabled)
    run_batches(videos, batch_size, run)
    return run


def packaged(log, jobs: FakeJobs, waits: list[float] | None = None) -> Run:
    run = fake_run(log, jobs, waits, shorts_enabled=True)
    package_shorts(run)
    return run


def test_a_run_packages_its_shorts_before_the_upload_and_uploads_them_after_their_video(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts_per_video=2)

    run = batches(log, jobs)

    assert jobs.calls == ["cleaner", "editor", "metadata", PACKAGE, PACKAGE, "uploader", UPLOAD, UPLOAD, "uploader",
                          "cleaner"]
    assert jobs.shorts.states() == [ON_YOUTUBE, ON_YOUTUBE]
    assert videos_made(run) == 1


def test_a_run_packages_the_shorts_earlier_runs_left_first_and_uploads_them_even_with_nothing_to_batch(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(PACKAGED, MADE, MADE))

    batches(log, jobs)

    assert jobs.calls == [PACKAGE, PACKAGE, "cleaner", "scraper", UPLOAD, UPLOAD, UPLOAD]
    assert jobs.shorts.states() == [ON_YOUTUBE] * 3


def test_with_shorts_off_a_run_leaves_the_shorts_alone(log, caplog):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts=FakeShorts(MADE, PACKAGED, ON_YOUTUBE))

    run = batches(log, jobs, shorts_enabled=False)
    summarize_shorts(run)

    assert jobs.calls == ["cleaner", "editor", "metadata", "uploader", "uploader", "cleaner"]
    assert jobs.shorts.states() == [MADE, PACKAGED, ON_YOUTUBE]
    assert not any("horts" in message for message in caplog.messages)


def test_the_shorts_of_a_video_that_lost_a_match_are_packaged_and_uploaded_only_once_it_is_let_go(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts_per_video=2,
                    editor=[fails_match("editor", "Edit failed.")])

    run = batches(log, jobs)

    # The scraper has no other match for the video, so it lets it go.
    assert jobs.calls[-3:] == ["scraper", UPLOAD, UPLOAD]
    assert jobs.shorts.states() == [ON_YOUTUBE, ON_YOUTUBE]
    assert videos_made(run) == 0


def test_the_shorts_are_packaged_even_once_uploads_are_paused(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), shorts_per_video=1,
                    uploader=[exits(JobExit.YOUTUBE_LIMIT, "quota")])

    run = batches(log, jobs, videos=2)
    assert run.uploads_paused
    assert jobs.shorts.states() == [PACKAGED, PACKAGED]

    jobs.shorts.add(MADE)
    package_shorts(run)
    assert jobs.shorts.states() == [PACKAGED] * 3


def test_the_shorts_change_neither_the_videos_made_nor_the_batches(log):
    def calls(shorts_per_video: int) -> tuple[list[str], int]:
        jobs = FakeJobs(FakeMatches(), new_videos=9, shorts_per_video=shorts_per_video)
        run = batches(log, jobs, videos=3, batch_size=2)
        return [call for call in jobs.calls if call not in (PACKAGE, UPLOAD)], videos_made(run)

    assert calls(4) == calls(0)
    assert calls(4)[1] == 3


def test_a_short_is_tried_again_after_a_temporary_failure(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(MADE), packaging={1: StepResult(JobExit.TEMPORARY, "killed")})
    waits = []

    run = fake_run(log, jobs, waits, shorts_enabled=True)
    run.sleep = lambda seconds: (waits.append(seconds), jobs.packaging.clear())
    package_shorts(run)

    assert waits == [SETTINGS.run.retry_waits_seconds[0]]
    assert jobs.shorts.states() == [PACKAGED]
    assert run.shorts.set_aside == {}


def test_a_short_that_keeps_failing_is_set_aside_for_the_run_and_the_next_ones_go_on(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(MADE, MADE, MADE),
                    packaging={1: StepResult(JobExit.TEMPORARY, "killed"), 2: StepResult(JobExit.SETUP, "not found")})
    waits = []

    run = packaged(log, jobs, waits)

    assert jobs.calls == [PACKAGE] * (RETRIES + 1 + 1 + 1)
    assert waits == SETTINGS.run.retry_waits_seconds
    assert jobs.shorts.states() == [MADE, MADE, PACKAGED]
    assert run.shorts.set_aside == {1: "killed", 2: "not found"}

    package_shorts(run)
    assert len(jobs.calls) == RETRIES + 3


def test_a_short_left_as_it_was_without_an_error_is_set_aside_too(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(MADE), packaging={1: StepResult(0)})

    run = packaged(log, jobs)

    assert jobs.calls == [PACKAGE]
    assert run.shorts.set_aside == {1: "The metadata job printed no reason."}


def test_the_steps_number_the_shorts(log, caplog):
    packaged(log, FakeJobs(FakeMatches(), shorts=FakeShorts(MADE, MADE, MADE),
                           packaging={1: StepResult(JobExit.SETUP, "not found")}))

    assert [message for message in caplog.messages if message.startswith("Packaging")] == [
        "Packaging short 1 of 3: s1.", "Packaging short 2 of 3: s2.", "Packaging short 3 of 3: s3."]


def test_the_summary_counts_the_run_s_shorts_and_tells_only_the_problems(log, caplog):
    shorts = FakeShorts(PACKAGED, MADE, MADE, MADE)
    jobs = FakeJobs(FakeMatches(), shorts=shorts,
                    packaging={3: "Its name is unknown.", 4: StepResult(JobExit.SETUP, "not found")})
    run = packaged(log, jobs)
    # What the editor did during the run.
    shorts.add(PACKAGED)
    shorts.add(PENDING)
    shorts.add(ShortState.SKIPPED, skip_reason=SkipReason.NO_ELIGIBLE_GOALS)
    shorts.add(FAILED, failed_stage=ShortStage.RENDER, error="Too long.")
    caplog.clear()

    summarize_shorts(run)

    problems = ["Short s3 failed at the metadata stage: Its name is unknown.",
                "Short s4 was set aside. The next run tries it again: not found",
                "Short s8 failed at the render stage: Too long."]
    assert caplog.messages == [
        "Shorts: 2 waiting for its upload, 2 failed, 1 set aside, 1 waiting to be made, 1 skipped (no eligible goals).",
        *(f"  {problem}" for problem in problems)]
    assert run.notices == problems
    assert failures(run) == []


def test_ready_shorts_are_no_reason_for_a_pop_up(log, caplog):
    run = packaged(log, FakeJobs(FakeMatches(), shorts=FakeShorts(MADE)))

    summarize_shorts(run)

    assert caplog.messages[-1] == "Shorts: 1 waiting for its upload."
    assert run.notices == []


def test_the_summary_says_nothing_without_shorts(log, caplog):
    run = packaged(log, FakeJobs(FakeMatches(), shorts=FakeShorts(PACKAGED)))

    summarize_shorts(run)

    assert caplog.messages == []


def test_a_db_down_at_the_summary_is_only_logged(log, caplog):
    run = packaged(log, FakeJobs(FakeMatches(), shorts=FakeShorts(MADE)))

    def db_down():
        raise psycopg.OperationalError("connection refused")

    run.open_shorts = db_down
    summarize_shorts(run)

    assert caplog.messages[-1] == "Could not count the shorts of this run: DB error: connection refused"
    assert run.notices == []


def test_a_run_takes_whether_shorts_are_on_from_the_settings(log):
    for enabled, states in [(True, [ON_YOUTUBE]), (False, [MADE])]:
        settings = copy.deepcopy(EXAMPLE_SETTINGS)
        settings["shorts"]["enabled"] = enabled
        jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(MADE))

        assert run_pipeline(fake_run(log, jobs), settings, "1") is True

        assert jobs.shorts.states() == states


def uploaded(log, jobs: FakeJobs, waits: list[float] | None = None) -> Run:
    run = fake_run(log, jobs, waits, shorts_enabled=True)
    upload_shorts(run)
    return run


def test_each_video_of_a_batch_is_followed_by_its_shorts(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), shorts_per_video=2)

    batches(log, jobs, videos=2)

    start = jobs.calls.index("uploader")
    assert jobs.calls[start:start + 6] == ["uploader", UPLOAD, UPLOAD, "uploader", UPLOAD, UPLOAD]


def test_the_shorts_of_a_video_in_progress_wait_and_those_of_a_failed_or_no_video_go_up(log):
    matches = FakeMatches(edited(titled=True), video(RENDERED, status=VideoStatus.FAILED), uploaded_to_youtube(),
                          video(RENDERED, status=VideoStatus.CLEANED), video(DOWNLOADED))
    shorts = FakeShorts()
    for video_id in (1, 2, 3, 4, 5, None):
        shorts.add(PACKAGED, video_id)

    uploaded(log, FakeJobs(matches, shorts=shorts))

    assert shorts.states() == [PACKAGED, ON_YOUTUBE, ON_YOUTUBE, ON_YOUTUBE, PACKAGED, ON_YOUTUBE]


def test_the_shorts_of_a_video_whose_upload_failed_go_up_at_the_end_of_the_stage(log):
    failed = takes_next("uploader", 1, "refused", status=VideoStatus.FAILED, error="refused")
    jobs = FakeJobs(FakeMatches(video(RENDERED)), shorts_per_video=1, uploader=[failed])

    batches(log, jobs)

    assert jobs.shorts.states() == [ON_YOUTUBE]


def test_the_limit_reached_by_a_short_pauses_the_uploads_and_ends_the_run(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), new_videos=1, shorts_per_video=1,
                    uploading={1: StepResult(JobExit.YOUTUBE_LIMIT, "10 uploads in the last 24 hours.")})

    run = batches(log, jobs, videos=3, batch_size=2)

    assert run.uploads_paused == "10 uploads in the last 24 hours."
    assert jobs.shorts.states() == [PACKAGED, PACKAGED]
    assert run.shorts.set_aside == {}
    assert (videos_made(run), jobs.scraped) == (1, [])
    assert run.notices == [
        "Uploads paused: 10 uploads in the last 24 hours. The next run uploads what is left.",
        "The run put 1 of 3 videos on YouTube: uploads are paused."]

    upload_shorts(run)
    assert jobs.calls.count(UPLOAD) == 1


def test_a_short_that_cannot_be_uploaded_is_set_aside_and_the_next_ones_go_up(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(PACKAGED, PACKAGED, PACKAGED),
                    uploading={1: StepResult(JobExit.SETUP, "forbidden"), 2: "Its package was deleted."})

    run = uploaded(log, jobs)
    summarize_shorts(run)

    assert jobs.shorts.states() == [PACKAGED, FAILED, ON_YOUTUBE]
    assert run.shorts.set_aside == {1: "forbidden"}
    assert run.notices == ["Short s1 was set aside. The next run tries it again: forbidden",
                           "Short s2 failed at the upload stage: Its package was deleted."]


def test_once_a_short_used_up_its_retries_the_others_wait_for_the_next_video(log):
    outage = StepResult(JobExit.TEMPORARY, "no network")
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), shorts=FakeShorts(PACKAGED, PACKAGED),
                    uploading={1: outage})
    waits = []

    run = uploaded(log, jobs, waits)

    assert waits == SETTINGS.run.retry_waits_seconds
    assert jobs.shorts.states() == [PACKAGED, PACKAGED]
    upload_shorts(run)
    assert jobs.calls == [UPLOAD] * (RETRIES + 1)

    run_batches(1, 1, run)
    assert jobs.shorts.states() == [PACKAGED, ON_YOUTUBE]
    assert videos_made(run) == 1


def test_the_processing_check_runs_for_the_shorts_alone_and_never_stops_the_run(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(ON_YOUTUBE), uploader=[exits(JobExit.SETUP, "forbidden")])
    run = fake_run(log, jobs, shorts_enabled=True)

    check_processing(PROCESSING_CHECK, run)

    assert jobs.calls == ["uploader"]
    assert run.notices == ["Warning: Could not check which shorts YouTube finished processing: uploader exited with "
                           "code 78: forbidden"]


def test_a_short_of_an_earlier_run_that_youtube_cannot_process_is_told(log):
    shorts = FakeShorts(ShortState.UPLOADED, ON_YOUTUBE)

    def rejects(matches: FakeMatches) -> StepResult:
        shorts.change(2, state=FAILED, failed_stage=ShortStage.UPLOAD, error="rejected (duplicate)")
        return StepResult(1, "1 short marked as failed.")

    run = batches(log, FakeJobs(FakeMatches(), shorts=shorts, uploader=[rejects]))
    summarize_shorts(run)

    assert "Short s2 failed at the upload stage: rejected (duplicate)" in run.notices
    assert not any(notice.startswith("Warning") for notice in run.notices)
