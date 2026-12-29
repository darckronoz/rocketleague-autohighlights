from dataclasses import replace

import psycopg
import pytest

from autohighlights_common.highlights import ShortState
from autohighlights_common.jobs import JobExit
from autohighlights_common.tops import TopStep

from fakes import (
    EXAMPLE_SETTINGS,
    RENDERED,
    SETTINGS,
    FakeJobs,
    FakeMatches,
    FakeShorts,
    FakeTops,
    FakeUser,
    exits,
    fake_run,
    video,
)
from popups import Answer
from readiness import CHECK
from run_pipeline import failures, run_batches, run_pipeline, run_top_job, videos_made
from stages import Run, log_summary
from steps import RunStopped, StepResult
from tops import make_top, summarize_tops

RECORD, EDIT, METADATA, UPLOAD = "top_record", "top_edit", "top_metadata", "top_upload"
WHOLE_TOP = [RECORD, EDIT, METADATA, UPLOAD]
VIDEO = ["editor", "metadata", "uploader"]
# The clean-up after a video or a top is on YouTube: the check of its processing, then the cleaner.
CLEAN_UP = ["uploader", "cleaner"]
POOL = SETTINGS.top.goals_to_pick_from
RETRIES = len(SETTINGS.run.retry_waits)


def batches(log, jobs: FakeJobs, videos: int = 1, user: FakeUser | None = None, enabled: bool = True,
            shorts_enabled: bool = False) -> Run:
    run = fake_run(log, jobs, user=user, shorts_enabled=shorts_enabled)
    run.top = SETTINGS.top.model_copy(update={"enabled": enabled})
    run_batches(videos, 1, run)
    return run


def job(change=None, exit_code: int = 0, last_line: str = ""):
    """A run of a top's job that does `change` to the tops."""

    def run(tops: FakeTops) -> StepResult:
        if change:
            change(tops)
        return StepResult(exit_code, last_line)

    return run


def changes(**fields):
    return lambda tops: setattr(tops, "top", replace(tops.top, **fields))


@pytest.mark.parametrize(("tops", "enabled"), [(FakeTops(goals=POOL - 1), True), (FakeTops(goals=POOL), False),
                                               (FakeTops(TopStep.EDIT), False)])
def test_a_run_makes_no_top_unless_one_is_due_and_they_are_on(log, tops, enabled):
    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=tops)

    assert videos_made(batches(log, jobs, enabled=enabled)) == 1

    assert jobs.calls == ["cleaner", *VIDEO, *CLEAN_UP]


def test_a_top_due_is_made_before_any_video_and_counts_as_one(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), tops=FakeTops(goals=POOL))

    run = batches(log, jobs, videos=2)

    assert jobs.calls == ["cleaner", *WHOLE_TOP, *CLEAN_UP, *VIDEO, *CLEAN_UP]
    assert videos_made(run) == 2 and run.notices == []


def test_a_top_that_becomes_due_in_a_run_is_made_before_its_next_video(log):
    tops = FakeTops()

    def upload(matches):
        tops.goals = POOL
        matches.change_video(1, thumbnail_set=True)
        return StepResult(0)

    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), tops=tops, uploader=[upload])

    run = batches(log, jobs, videos=2)

    assert jobs.calls == ["cleaner", *VIDEO, *CLEAN_UP, *WHOLE_TOP, *CLEAN_UP]
    assert run.tops.made == {1: 1} and videos_made(run) == 2


@pytest.mark.parametrize("step", list(TopStep))
def test_a_run_goes_on_with_the_top_a_stopped_one_left(log, step):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(step))

    batches(log, jobs)

    assert jobs.calls == ["cleaner", *WHOLE_TOP[list(TopStep).index(step):], *CLEAN_UP]


def test_the_ready_shorts_go_up_after_the_top(log):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.UPLOAD), shorts=FakeShorts(ShortState.READY))

    batches(log, jobs, shorts_enabled=True)

    assert jobs.calls == ["cleaner", UPLOAD, "shorts_upload", *CLEAN_UP]


@pytest.mark.parametrize("step", WHOLE_TOP)
def test_a_top_that_fails_is_left_for_the_next_run_and_the_videos_go_on(log, caplog, step):
    jobs = FakeJobs(FakeMatches(video(RENDERED), video(RENDERED)), tops=FakeTops(TopStep(step.removeprefix("top_"))),
                    **{step: [exits(JobExit.SETUP, "The disk is full.")]})

    run = batches(log, jobs, videos=2)
    log_summary(run)

    assert jobs.calls == ["cleaner", step, *VIDEO, *CLEAN_UP, *VIDEO, *CLEAN_UP]
    assert videos_made(run) == 2
    assert run.notices == [f"Top 1 was left for the next run, which goes on with it. {step}: The disk is full."]
    assert failures(run) == [f"Failed in the {step}: top 1: The disk is full."]
    assert f"  {failures(run)[0]}" in caplog.messages


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_job_that_changes_nothing_never_runs_forever(log, exit_code):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.EDIT), top_edit=[exits(exit_code, "Nothing.")])

    assert make_top(fake_run(log, jobs)) is False

    assert jobs.calls == [EDIT]


def test_a_temporary_failure_is_tried_again_and_progress_starts_the_waits_over(log):
    temporary = JobExit.TEMPORARY
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.RECORD), top_record=[
        job(exit_code=temporary), job(changes(id=1, missing_clips=3), temporary), job(exit_code=temporary)])
    waits = []

    assert make_top(fake_run(log, jobs, waits)) is True

    first, second = SETTINGS.run.retry_waits_seconds[:2]
    assert waits == [first, first, second]
    assert jobs.calls == [RECORD] * 3 + WHOLE_TOP


def test_a_top_is_left_once_its_retries_are_used_up(log):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.UPLOAD),
                    top_upload=[exits(JobExit.TEMPORARY, "No network.")] * (RETRIES + 1))
    waits = []

    run = fake_run(log, jobs, waits)

    assert make_top(run) is False and waits == SETTINGS.run.retry_waits_seconds
    assert f"temporary error {RETRIES + 1} times in a row: No network." in run.tops.set_aside


def needs_user():
    return FakeJobs(FakeMatches(video(RENDERED)), tops=FakeTops(TopStep.RECORD),
                    top_record=[exits(JobExit.NEEDS_USER, "OBS is closed.")])


def test_the_user_can_fix_what_the_top_needs(log):
    jobs, user = needs_user(), FakeUser(Answer.TRY_AGAIN)

    run = batches(log, jobs, user=user)

    assert jobs.calls == ["cleaner", RECORD, *WHOLE_TOP, *CLEAN_UP] and run.notices == []
    assert "The top_record needs you for top 1:\n\nOBS is closed." in user.questions[0][0]


@pytest.mark.parametrize(("answer", "why"), [(Answer.CONTINUE, "you chose"), (None, "nobody answered within 5 min")])
def test_a_top_the_user_leaves_waits_for_the_next_run_and_is_no_failure(log, answer, why):
    jobs = needs_user()

    run = batches(log, jobs, user=FakeUser(answer))

    assert jobs.calls == ["cleaner", RECORD, *VIDEO, *CLEAN_UP] and videos_made(run) == 1
    assert run.notices == ["Top 1 was left for the next run, which goes on with it. top_record: OBS is closed. It was "
                           f"left, as {why}."]
    assert failures(run) == []


def test_the_user_can_stop_the_run_at_a_top(log):
    with pytest.raises(RunStopped, match="you chose to stop it when the top_record needed you for top 1"):
        batches(log, needs_user(), user=FakeUser(Answer.CANCEL))


def test_the_upload_limit_pauses_the_uploads_and_ends_the_run_with_the_top_ready(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=FakeTops(TopStep.METADATA),
                    top_upload=[exits(JobExit.YOUTUBE_LIMIT, "10 uploads in the last 24 hours.")])

    run = batches(log, jobs)

    assert jobs.calls == ["cleaner", METADATA, UPLOAD]
    assert run.uploads_paused == "10 uploads in the last 24 hours." and jobs.tops.top.step is TopStep.UPLOAD
    assert run.tops.set_aside is None and run.notices[-1].endswith("on YouTube: uploads are paused.")
    assert make_top(run) is False and jobs.calls[-1] == UPLOAD and len(jobs.calls) == 3


def test_a_clip_the_editor_cannot_use_is_recorded_again_but_not_forever(log):
    unusable = job(changes(step=TopStep.RECORD, missing_clips=1), 1, "The replay clip can't be used.")
    limit = SETTINGS.top.max_failed_goals

    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.EDIT), top_edit=[unusable] * (limit - 1))
    assert make_top(fake_run(log, jobs)) is True
    assert jobs.calls == [EDIT, RECORD] * (limit - 1) + [EDIT, METADATA, UPLOAD]

    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.EDIT), top_edit=[unusable] * limit)
    run = fake_run(log, jobs)
    assert make_top(run) is False
    assert "3 clips could not be used in this run: The replay clip can't be used." in run.tops.set_aside


def test_a_top_without_enough_goals_left_is_told_and_waits(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=FakeTops(TopStep.RECORD),
                    top_record=[job(lambda tops: setattr(tops, "top", None))])

    run = batches(log, jobs)

    assert jobs.calls == ["cleaner", RECORD, *VIDEO, *CLEAN_UP]
    assert run.notices[0].startswith("Top 1 waits for more goals")


def test_a_top_youtube_loses_before_its_thumbnail_does_not_count(log):
    def lose(tops: FakeTops) -> None:
        tops.top, tops.errors = None, {1: (1, "YouTube no longer has it: 404.")}

    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=FakeTops(TopStep.UPLOAD), top_upload=[job(lose, 1)])

    run = batches(log, jobs)

    assert run.tops.made == {} and videos_made(run) == 1
    assert run.notices == ["Top 1 failed: YouTube no longer has it: 404. Its goals and its number stay used."]


def test_a_thumbnail_youtube_refused_is_told(log):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.UPLOAD))
    jobs.tops.warning = "YouTube refused the thumbnail."

    run = batches(log, jobs)

    assert videos_made(run) == 1 and run.notices == ["Warning for top 1: YouTube refused the thumbnail."]


@pytest.mark.parametrize("earlier", [True, False])
def test_a_top_youtube_could_not_process_is_told_and_a_video_takes_its_place(log, earlier):
    tops = FakeTops(processing=(1,)) if earlier else FakeTops(TopStep.UPLOAD)

    def reject(matches):
        tops.fail_processing(1, "YouTube reports the video as rejected")
        return StepResult(1, "1 top marked as failed.")

    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=tops, uploader=[reject])

    run = batches(log, jobs)

    made = ["uploader", "cleaner"] if earlier else ["cleaner", UPLOAD, *CLEAN_UP]
    assert jobs.calls == [*made, *VIDEO, *CLEAN_UP] and videos_made(run) == 1
    assert run.notices == [
        "Top 1 failed: YouTube reports the video as rejected. Its goals and its number stay used."]
    assert failures(run) == ["Failed in the uploader: top 1: YouTube reports the video as rejected"]


def test_a_failed_check_of_only_the_tops_processing_never_stops_the_run(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED)), tops=FakeTops(processing=(1,)),
                    uploader=[exits(JobExit.SETUP, "forbidden")])

    run = batches(log, jobs)

    assert videos_made(run) == 1
    assert run.notices[0].startswith("Warning: Could not check which tops YouTube finished processing")


def test_the_summary_says_what_the_run_did_with_the_tops(log, caplog):
    run = batches(log, FakeJobs(FakeMatches(), tops=FakeTops(goals=POOL)))
    run.open_tops().goals = 18
    caplog.clear()

    summarize_tops(run)

    assert caplog.messages == ["Top 1 is on YouTube.", f"Goals waiting for the next top: 18 of {POOL}."]


def test_a_db_down_at_the_summary_is_only_logged_and_a_run_that_never_looked_says_nothing(log, caplog):
    run = fake_run(log, FakeJobs(FakeMatches()))
    summarize_tops(run)
    assert caplog.messages == []

    def db_down():
        raise psycopg.OperationalError("connection refused")

    run.tops.looked, run.open_tops = True, db_down
    summarize_tops(run)
    assert caplog.messages == [
        "Could not count the goals that wait for a top: DB error: connection refused"]


def test_a_run_takes_the_settings_of_the_tops(log):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.UPLOAD))
    settings = {**EXAMPLE_SETTINGS, "top": {**EXAMPLE_SETTINGS["top"], "enabled": False}}

    run_pipeline(fake_run(log, jobs), settings, "1")

    assert UPLOAD not in jobs.calls


@pytest.mark.parametrize(("tops", "calls", "succeeds"), [
    (FakeTops(goals=POOL), WHOLE_TOP, True), (FakeTops(goals=18), [], True), (FakeTops(TopStep.EDIT), [EDIT], False),
])
def test_the_top_job_makes_the_whole_top_even_with_tops_off(log, caplog, tops, calls, succeeds):
    jobs = FakeJobs(FakeMatches(), tops=tops, top_edit=[] if succeeds else [exits(JobExit.SETUP, "No disk.")])
    settings = {**EXAMPLE_SETTINGS, "top": {**EXAMPLE_SETTINGS["top"], "enabled": False}}

    assert run_top_job(fake_run(log, jobs), settings) is succeeds

    assert [call for call in jobs.calls if call in WHOLE_TOP] == calls
    if not calls:
        assert caplog.messages[-1] == f"Goals waiting for the next top: 18 of {POOL}."


def test_the_check_of_the_top_job_checks_its_four_jobs_and_makes_nothing(log):
    jobs = FakeJobs(FakeMatches(), tops=FakeTops(TopStep.RECORD), checks={RECORD: [exits(JobExit.SETUP, "No OBS.")]})

    assert run_top_job(fake_run(log, jobs), EXAMPLE_SETTINGS, check_only=True) is False

    assert jobs.calls[-4:] == [f"{name} {CHECK}" for name in WHOLE_TOP]
