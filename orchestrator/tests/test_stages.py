import psycopg
import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchStatus

from fakes import STAGE_OF, FakeJobs, FakeMatches, exits, fake_run, match, succeeds, takes_next
from run_pipeline import PROCESSING_CHECK, SCRAPE
from stages import FailedMatch, Run, StageResult, check_processing, log_summary, run_job, run_stage
from steps import RunStopped, StepResult

DOWNLOAD = STAGE_OF["downloader"]
RENDER = STAGE_OF["renderer"]
UPLOAD = STAGE_OF["uploader"]


def stage_result(stage, batch_size, matches, jobs, log, waits=None) -> StageResult:
    result = StageResult(stage)
    run_stage(stage, batch_size, result, Run(log, matches, jobs, (waits if waits is not None else []).append))
    return result


def test_run_stage_takes_one_match_per_run_until_the_batch_is_done(log, caplog):
    matches = FakeMatches(*(match(MatchStatus.DOWNLOADED) for _ in range(3)))
    jobs = FakeJobs(matches)

    result = stage_result(RENDER, 2, matches, jobs, log)

    first, second, third = matches.rows.values()
    assert jobs.calls == ["renderer", "renderer"]
    assert matches.statuses() == [MatchStatus.RENDERED, MatchStatus.RENDERED, MatchStatus.DOWNLOADED]
    assert (result.done, result.failed) == (2, [])
    assert caplog.messages == [
        f"Rendering match 1 of 2: {first.ballchasing_id}.",
        f"Rendered: {first.ballchasing_id}.",
        f"Rendering match 2 of 2: {second.ballchasing_id}.",
        f"Rendered: {second.ballchasing_id}.",
    ]


def test_run_stage_ends_when_no_match_is_left(log):
    matches = FakeMatches(match(MatchStatus.READY), match(MatchStatus.DOWNLOADED))
    jobs = FakeJobs(matches)

    result = stage_result(DOWNLOAD, 5, matches, jobs, log)

    assert jobs.calls == ["downloader"]
    assert result.done == 1


def test_run_stage_runs_nothing_when_no_match_waits(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.CLEANED)))

    result = stage_result(DOWNLOAD, 5, jobs.matches, jobs, log)

    assert jobs.calls == []
    assert result.done == 0


def test_run_stage_counts_a_failed_match_and_goes_on_with_the_next(log, caplog):
    matches = FakeMatches(*(match(MatchStatus.READY) for _ in range(3)))
    gone = takes_next("downloader", exit_code=1, status=MatchStatus.FAILED, error="The replay is gone.")
    jobs = FakeJobs(matches, downloader=[gone])

    result = stage_result(DOWNLOAD, 2, matches, jobs, log)

    first = matches.rows[1]
    assert jobs.calls == ["downloader", "downloader"]
    assert matches.statuses() == [MatchStatus.FAILED, MatchStatus.DOWNLOADED, MatchStatus.READY]
    assert result.done == 1
    assert result.failed == [FailedMatch(first.ballchasing_id, "downloader", "The replay is gone.")]
    assert f"Failed: {first.ballchasing_id}: The replay is gone." in caplog.messages


def test_run_stage_renders_the_same_match_again_after_a_failed_attempt_without_counting_it(log, caplog):
    matches = FakeMatches(match(MatchStatus.DOWNLOADED), match(MatchStatus.DOWNLOADED))
    attempt_failed = takes_next("renderer", exit_code=1, render_attempts=1)
    jobs = FakeJobs(matches, renderer=[attempt_failed])

    result = stage_result(RENDER, 1, matches, jobs, log)

    first = matches.rows[1]
    assert jobs.calls == ["renderer", "renderer"]
    assert matches.statuses() == [MatchStatus.RENDERED, MatchStatus.DOWNLOADED]
    assert result.done == 1
    assert f"Trying {first.ballchasing_id} again: its render attempt 1 failed." in caplog.messages


@pytest.mark.parametrize("exit_code", [1, 0])
def test_run_stage_stops_the_run_when_a_job_leaves_its_match_as_it_was(log, exit_code):
    matches = FakeMatches(match(MatchStatus.DOWNLOADED), match(MatchStatus.DOWNLOADED))
    jobs = FakeJobs(matches, renderer=[succeeds("renderer"), exits(exit_code)])
    result = StageResult(RENDER)

    with pytest.raises(RunStopped) as stopped:
        run_stage(RENDER, 5, result, fake_run(log, jobs))

    second = matches.rows[2]
    assert str(stopped.value) == (f"renderer exited with code {exit_code} and match {second.ballchasing_id} is still "
                                  "downloaded. It printed nothing.")
    assert jobs.calls == ["renderer", "renderer"]
    assert result.done == 1


def test_run_stage_counts_a_match_done_even_when_its_job_exits_with_an_error(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True))
    # The uploader exits with an error when YouTube could not process an earlier video, after uploading this one.
    jobs = FakeJobs(matches, uploader=[takes_next("uploader", exit_code=1, thumbnail_set=True)])

    result = stage_result(UPLOAD, 5, matches, jobs, log)

    assert (result.done, result.failed) == (1, [])


def test_run_stage_stops_the_run_when_the_db_cannot_be_read(log):
    def unreachable():
        raise psycopg.OperationalError("connection refused")

    with pytest.raises(RunStopped, match=r"^DB error: connection refused$"):
        stage_result(DOWNLOAD, 5, unreachable, FakeJobs(FakeMatches()), log)


def test_run_stage_stops_the_run_when_a_job_cannot_start(log):
    def missing(step, log):
        raise FileNotFoundError("no such file")

    with pytest.raises(RunStopped, match=r"^could not run docker: no such file$"):
        stage_result(DOWNLOAD, 5, FakeMatches(match(MatchStatus.READY)), missing, log)


def test_run_stage_tries_the_same_match_again_after_a_temporary_failure(log, caplog):
    matches = FakeMatches(match(MatchStatus.READY), match(MatchStatus.READY))
    timeout = exits(JobExit.TEMPORARY, "Request to ballchasing failed: timed out")
    jobs = FakeJobs(matches, downloader=[timeout, timeout])
    waits = []

    result = stage_result(DOWNLOAD, 1, matches, jobs, log, waits)

    first = matches.rows[1]
    assert jobs.calls == ["downloader"] * 3
    assert waits == [30, 60]
    assert matches.statuses() == [MatchStatus.DOWNLOADED, MatchStatus.READY]
    assert result.done == 1
    assert ("Trying the downloader again in 30 s (retry 1 of 3): it failed with a temporary error: Request to "
            "ballchasing failed: timed out") in caplog.messages
    assert f"Downloaded: {first.ballchasing_id}." in caplog.messages


def test_run_stage_counts_the_retries_of_each_match_on_their_own(log):
    matches = FakeMatches(match(MatchStatus.READY), match(MatchStatus.READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.TEMPORARY), succeeds("downloader"), exits(JobExit.TEMPORARY)])
    waits = []

    stage_result(DOWNLOAD, 2, matches, jobs, log, waits)

    assert waits == [30, 30]
    assert matches.statuses() == [MatchStatus.DOWNLOADED, MatchStatus.DOWNLOADED]


def test_run_stage_stops_the_run_once_the_retries_are_used_up(log):
    matches = FakeMatches(match(MatchStatus.READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.TEMPORARY, "ballchasing API error: 503")] * 4)
    waits = []

    with pytest.raises(RunStopped, match=r"^downloader failed with a temporary error 4 times in a row: "
                                         r"ballchasing API error: 503$"):
        stage_result(DOWNLOAD, 5, matches, jobs, log, waits)

    assert waits == [30, 60, 120]
    assert matches.statuses() == [MatchStatus.READY]


def test_run_stage_stops_the_run_with_the_jobs_last_line(log):
    matches = FakeMatches(match(MatchStatus.READY))
    jobs = FakeJobs(matches, downloader=[exits(JobExit.SETUP, "ballchasing API error: 401 Unauthorized")])

    with pytest.raises(RunStopped) as stopped:
        stage_result(DOWNLOAD, 5, matches, jobs, log)

    assert str(stopped.value) == (f"downloader exited with code 78 and match {matches.rows[1].ballchasing_id} is "
                                  "still ready: ballchasing API error: 401 Unauthorized")
    assert jobs.calls == ["downloader"]


def test_run_job_runs_a_job_again_after_a_temporary_failure(log):
    jobs = FakeJobs(FakeMatches(), scraper=[exits(JobExit.TEMPORARY), exits(0, "Registered: 5 new replays.")])
    waits = []

    result = run_job(SCRAPE, fake_run(log, jobs, waits))

    assert result == StepResult(0, "Registered: 5 new replays.")
    assert jobs.calls == ["scraper", "scraper"]
    assert waits == [30]


def test_run_job_returns_any_other_failure_without_trying_again(log):
    jobs = FakeJobs(FakeMatches(), scraper=[exits(JobExit.SETUP, "Check the token.")])

    assert run_job(SCRAPE, fake_run(log, jobs)) == StepResult(78, "Check the token.")
    assert jobs.calls == ["scraper"]


def test_check_processing_runs_the_uploader_when_videos_wait_on_youtube_and_none_waits_to_upload(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == ["uploader"]


def test_check_processing_runs_nothing_when_no_video_waits_on_youtube(log):
    matches = FakeMatches(match(MatchStatus.UPLOADED))
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == []


def test_check_processing_runs_nothing_when_a_video_waits_to_be_uploaded_as_the_uploader_would_upload_it(log):
    matches = FakeMatches(
        match(MatchStatus.EDITED, titled=True, thumbnail_set=True),
        match(MatchStatus.EDITED, titled=True),
    )
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, fake_run(log, jobs))

    assert jobs.calls == []


def test_check_processing_stops_the_run_when_the_uploader_fails_without_changing_any_video(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))

    jobs = FakeJobs(matches, uploader=[exits(JobExit.SETUP, "YouTube sign-in failed.")])

    with pytest.raises(RunStopped, match=r"^uploader exited with code 78: YouTube sign-in failed\.$"):
        check_processing(PROCESSING_CHECK, fake_run(log, jobs))


def test_check_processing_tries_again_after_a_temporary_failure(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))
    jobs = FakeJobs(matches, uploader=[exits(JobExit.TEMPORARY, "Request to YouTube failed: timed out")])
    waits = []

    check_processing(PROCESSING_CHECK, fake_run(log, jobs, waits))

    assert jobs.calls == ["uploader", "uploader"]
    assert waits == [30]


def test_check_processing_goes_on_when_the_uploader_failed_a_video_that_youtube_could_not_process(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))

    def youtube_rejected(fake: FakeMatches) -> StepResult:
        fake.change(1, status=MatchStatus.FAILED, error="YouTube reports the video as rejected (duplicate)")
        return StepResult(1)

    check_processing(PROCESSING_CHECK, fake_run(log, FakeJobs(matches, uploader=[youtube_rejected])))

    assert matches.statuses() == [MatchStatus.FAILED]


def test_log_summary_lists_each_stage_then_each_failed_match(log, caplog):
    failed = match(MatchStatus.FAILED)
    download, render = StageResult(DOWNLOAD, done=2), StageResult(RENDER, done=1)
    render.failed.append(FailedMatch(failed.ballchasing_id, "renderer", "Render rejected: no pro in the replay."))

    log_summary([download, render], log)

    assert caplog.messages == [
        "Summary:",
        "  Downloaded: 2.",
        "  Rendered: 1, 1 failed.",
        f"  Failed in the renderer: {failed.ballchasing_id}: Render rejected: no pro in the replay.",
    ]


def test_log_summary_logs_nothing_before_any_stage_started(log, caplog):
    log_summary([], log)

    assert caplog.messages == []
