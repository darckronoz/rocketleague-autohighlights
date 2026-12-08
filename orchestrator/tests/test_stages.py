import psycopg
import pytest

from autohighlights_common.matches import MatchStatus

from fakes import STAGE_OF, FakeJobs, FakeMatches, exits, match, succeeds, takes_next
from run_pipeline import PROCESSING_CHECK
from stages import FailedMatch, StageResult, check_processing, log_summary, run_stage
from steps import RunStopped

DOWNLOAD = STAGE_OF["downloader"]
RENDER = STAGE_OF["renderer"]
UPLOAD = STAGE_OF["uploader"]


def stage_result(stage, batch_size, matches, jobs, log) -> StageResult:
    result = StageResult(stage)
    run_stage(stage, batch_size, result, log, matches, jobs)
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
        run_stage(RENDER, 5, result, log, matches, jobs)

    second = matches.rows[2]
    assert str(stopped.value) == (f"renderer exited with code {exit_code} and match {second.ballchasing_id} is still "
                                  "downloaded. Its output above says why.")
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


def test_check_processing_runs_the_uploader_when_videos_wait_on_youtube_and_none_waits_to_upload(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, log, matches, jobs)

    assert jobs.calls == ["uploader"]


def test_check_processing_runs_nothing_when_no_video_waits_on_youtube(log):
    matches = FakeMatches(match(MatchStatus.UPLOADED))
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, log, matches, jobs)

    assert jobs.calls == []


def test_check_processing_runs_nothing_when_a_video_waits_to_be_uploaded_as_the_uploader_would_upload_it(log):
    matches = FakeMatches(
        match(MatchStatus.EDITED, titled=True, thumbnail_set=True),
        match(MatchStatus.EDITED, titled=True),
    )
    jobs = FakeJobs(matches)

    check_processing(PROCESSING_CHECK, log, matches, jobs)

    assert jobs.calls == []


def test_check_processing_stops_the_run_when_the_uploader_fails_without_changing_any_video(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))

    with pytest.raises(RunStopped, match=r"^uploader exited with code 1\. Its output above says why\.$"):
        check_processing(PROCESSING_CHECK, log, matches, FakeJobs(matches, uploader=[exits(1)]))


def test_check_processing_goes_on_when_the_uploader_failed_a_video_that_youtube_could_not_process(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True))

    def youtube_rejected(fake: FakeMatches) -> int:
        fake.change(1, status=MatchStatus.FAILED, error="YouTube reports the video as rejected (duplicate)")
        return 1

    check_processing(PROCESSING_CHECK, log, matches, FakeJobs(matches, uploader=[youtube_rejected]))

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
