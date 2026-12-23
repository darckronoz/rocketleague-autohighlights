import copy

import psycopg

from autohighlights_common.highlights import ShortStage, ShortState, SkipReason
from autohighlights_common.jobs import JobExit

from fakes import (
    EXAMPLE_SETTINGS,
    RENDERED,
    SETTINGS,
    FakeJobs,
    FakeMatches,
    FakeShorts,
    exits,
    fails_match,
    fake_run,
    video,
)
from run_pipeline import failures, run_batches, run_pipeline, videos_made
from shorts import package_shorts, summarize_shorts
from stages import Run
from steps import StepResult

PENDING, MADE, PACKAGED, FAILED = (ShortState.PENDING_RENDER, ShortState.RENDERED, ShortState.READY,
                                   ShortState.FAILED)
PACKAGE = "shorts_metadata"
RETRIES = len(SETTINGS.run.retry_waits)


def batches(log, jobs: FakeJobs, videos: int = 1, batch_size: int = 5, shorts_enabled: bool = True) -> Run:
    run = fake_run(log, jobs, shorts_enabled=shorts_enabled)
    run_batches(videos, batch_size, run)
    return run


def packaged(log, jobs: FakeJobs, waits: list[float] | None = None) -> Run:
    run = fake_run(log, jobs, waits, shorts_enabled=True)
    package_shorts(run)
    return run


def test_a_run_packages_its_shorts_after_the_edit_and_before_the_upload(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts_per_video=2)

    run = batches(log, jobs)

    assert jobs.calls == ["cleaner", "editor", "metadata", PACKAGE, PACKAGE, "uploader", "uploader", "cleaner"]
    assert jobs.shorts.states() == [PACKAGED, PACKAGED]
    assert videos_made(run) == 1


def test_a_run_packages_the_shorts_earlier_runs_left_before_its_first_clean_up(log):
    jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(PACKAGED, MADE, MADE))

    batches(log, jobs)

    assert jobs.calls == [PACKAGE, PACKAGE, "cleaner", "scraper"]
    assert jobs.shorts.states() == [PACKAGED] * 3


def test_with_shorts_off_a_run_leaves_the_shorts_alone(log, caplog):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts=FakeShorts(MADE))

    run = batches(log, jobs, shorts_enabled=False)
    summarize_shorts(run)

    assert jobs.calls == ["cleaner", "editor", "metadata", "uploader", "uploader", "cleaner"]
    assert jobs.shorts.states() == [MADE]
    assert not any("horts" in message for message in caplog.messages)


def test_the_shorts_of_a_video_whose_edit_failed_are_packaged(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)), shorts_per_video=2,
                    editor=[fails_match("editor", "Edit failed.")])

    run = batches(log, jobs)

    assert jobs.shorts.states() == [PACKAGED, PACKAGED]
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
        return [call for call in jobs.calls if call != PACKAGE], videos_made(run)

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
        "Shorts: 2 ready, 2 failed, 1 set aside, 1 waiting to be made, 1 skipped (no eligible goals).",
        *(f"  {problem}" for problem in problems)]
    assert run.notices == problems
    assert failures(run) == []


def test_ready_shorts_are_no_reason_for_a_pop_up(log, caplog):
    run = packaged(log, FakeJobs(FakeMatches(), shorts=FakeShorts(MADE)))

    summarize_shorts(run)

    assert caplog.messages[-1] == "Shorts: 1 ready."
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
    for enabled, states in [(True, [PACKAGED]), (False, [MADE])]:
        settings = copy.deepcopy(EXAMPLE_SETTINGS)
        settings["shorts"]["enabled"] = enabled
        jobs = FakeJobs(FakeMatches(), shorts=FakeShorts(MADE))

        assert run_pipeline(fake_run(log, jobs), settings, "1") is True

        assert jobs.shorts.states() == states
