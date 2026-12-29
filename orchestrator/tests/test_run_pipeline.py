import copy
import json
import re
from datetime import date, timedelta

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchStatus
from autohighlights_common.videos import VideoStatus

from fakes import (
    DOWNLOADED,
    EXAMPLE_SETTINGS,
    READY,
    RENDERED,
    SETTINGS,
    FakeJobs,
    FakeMatches,
    FakeUser,
    edited,
    exits,
    fails_match,
    fake_run,
    found_line,
    succeeds,
    uploaded_to_youtube,
    video,
)
from popups import Answer, Buttons
from readiness import CHECK, CHECKS
from run_pipeline import (
    JOBS,
    STAGES,
    UPLOAD,
    WAITING_LISTED,
    ask_about_waiting,
    job_run_step,
    log_file,
    open_log,
    parse_arguments,
    run_batches,
    run_one_job,
    run_pipeline,
    run_result,
    run_settings,
    run_stopped,
    save_result,
    stop_without_log,
    tell_notices,
)
from settings import SettingsError
from stages import Run
from status import Progress, RunResult, read_result, read_status, status_file
from steps import REPO_DIR, RunStopped, StepResult

DAY = date(2026, 12, 5)


def test_open_log_creates_the_folder_and_appends_each_run_to_the_day_file(tmp_path, capsys):
    folder = tmp_path / "logs"

    with open_log(folder, DAY) as log:
        log.info("first run")
    with open_log(folder, DAY) as log:
        log.info("second run ñ")

    lines = log_file(folder, DAY).read_text(encoding="utf-8").splitlines()
    assert log_file(folder, DAY).name == "orchestrator-2026-12-05.log"
    assert [line.split(" ", 2)[2] for line in lines] == ["first run", "second run ñ"]
    assert all(re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", line) for line in lines)
    assert capsys.readouterr().out.splitlines()[-1].endswith("second run ñ")


def test_the_stages_run_the_jobs_from_download_to_upload():
    assert [stage.step.name for stage in STAGES] == ["downloader", "renderer", "editor", "metadata", "uploader"]


def test_each_stage_counts_the_matches_or_videos_its_job_takes():
    matches = FakeMatches(
        video(READY, DOWNLOADED, RENDERED),
        video(DOWNLOADED, RENDERED),
        video(RENDERED, RENDERED),
        edited(),
        edited(titled=True),
        uploaded_to_youtube(),
        video(READY, DOWNLOADED, status=VideoStatus.WAITING_FOR_USER),
        video(READY, DOWNLOADED, status=VideoStatus.INCOMPLETE),
        video(RENDERED, status=VideoStatus.FAILED),
        video(RENDERED, status=VideoStatus.UPLOADED),
    )

    assert [stage.queue.count(matches) for stage in STAGES] == [1, 2, 1, 1, 1]


def batches(log, jobs: FakeJobs, videos: int, batch_size: int = 5, user: FakeUser | None = None) -> Run:
    """A run of `jobs` that puts `videos` videos on YouTube in batches of `batch_size`. Nobody answers by default."""
    run = fake_run(log, jobs, user=user)
    run_batches(videos, batch_size, run)
    return run


def test_run_batches_cleans_scrapes_takes_the_batch_through_every_job_then_checks_youtube_and_cleans(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=10)

    run = batches(log, jobs, videos=2)

    assert jobs.calls == [
        "cleaner",
        "scraper",
        *["downloader"] * 4,
        *["renderer"] * 4,
        "editor", "editor",
        "metadata", "metadata",
        "uploader", "uploader",
        "uploader",
        "cleaner",
    ]
    assert jobs.scraped == [2]
    assert jobs.matches.on_youtube() == [1, 2]
    assert [(result.stage, result.done) for result in run.results] == list(zip(STAGES, [4, 4, 2, 2, 2]))
    assert caplog.messages[0] == "Putting 2 videos on YouTube, in batches of up to 5."
    assert caplog.messages[-1] == "Videos on YouTube: 2 of 2."
    assert run.notices == []


def test_run_batches_finishes_the_videos_in_progress_and_scrapes_only_the_rest(log, caplog):
    matches = FakeMatches(video(DOWNLOADED, RENDERED, READY), video(RENDERED, RENDERED), edited(titled=True))
    jobs = FakeJobs(matches, new_videos=20)

    run = batches(log, jobs, videos=10, batch_size=5)

    assert jobs.scraped == [2, 5]
    assert matches.on_youtube() == list(range(1, 11))
    assert [result.done for result in run.results] == [15, 16, 9, 9, 10]
    assert [message for message in caplog.messages if message.startswith("Batch")] == [
        "Batch 1: 0 of 10 videos on YouTube so far.",
        "Batch 2: 5 of 10 videos on YouTube so far.",
    ]
    assert caplog.messages[-1] == "Videos on YouTube: 10 of 10."
    assert run.notices == []


def test_run_batches_finishes_only_the_videos_closest_to_youtube_when_more_are_in_progress_than_needed(log):
    matches = FakeMatches(*(video(READY, READY) for _ in range(4)), edited(titled=True), edited(titled=True))
    jobs = FakeJobs(matches, new_videos=5)

    batches(log, jobs, videos=3)

    assert jobs.calls == [
        "cleaner",
        "downloader", "downloader", "renderer", "renderer", "editor", "metadata", "uploader", "uploader", "uploader",
        "uploader", "cleaner",
    ]
    assert jobs.scraped == []
    assert matches.on_youtube() == [1, 5, 6]
    assert [matches.statuses_of(video_id) for video_id in (2, 3, 4)] == [[READY, READY]] * 3


def test_run_batches_gets_to_its_video_when_one_outside_the_batch_is_ahead_in_line(log):
    """Video 2 is closer to YouTube, but the renderer takes the oldest video's match first."""
    matches = FakeMatches(video(DOWNLOADED, READY), video(RENDERED, DOWNLOADED))
    jobs = FakeJobs(matches)

    batches(log, jobs, videos=1)

    assert jobs.calls == ["cleaner", "renderer", "renderer", "editor", "metadata", "uploader", "uploader", "cleaner"]
    assert matches.on_youtube() == [2]
    assert matches.statuses_of(1) == [RENDERED, READY]


def test_run_batches_counts_neither_videos_waiting_for_the_user_nor_failed_ones_nor_those_youtube_has(log):
    matches = FakeMatches(
        video(DOWNLOADED, DOWNLOADED, status=VideoStatus.WAITING_FOR_USER, error="OBS is not running."),
        video(RENDERED, status=VideoStatus.FAILED),
        uploaded_to_youtube(),
        video(RENDERED, status=VideoStatus.UPLOADED),
    )
    jobs = FakeJobs(matches, new_videos=5)

    batches(log, jobs, videos=2, user=FakeUser(Answer.NO))

    assert jobs.scraped == [2]
    assert matches.videos[1].status == VideoStatus.WAITING_FOR_USER
    assert matches.on_youtube() == [3, 5, 6]


CORRUPTED = "Render rejected: corrupted."


def test_run_batches_gives_a_video_that_lost_a_match_another_one_in_the_next_batch(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=2, spare_matches=1, renderer=[fails_match("renderer", CORRUPTED)])

    run = batches(log, jobs, videos=2, batch_size=2)

    assert jobs.scraped == [2, 1]
    assert jobs.calls.count("downloader") == jobs.calls.count("renderer") == 5
    assert jobs.matches.match_statuses() == [MatchStatus.FAILED, *[RENDERED] * 4]
    assert jobs.matches.on_youtube() == [1, 2]
    assert caplog.messages[-1] == "Videos on YouTube: 2 of 2."
    assert run.notices == []


def test_run_batches_makes_another_video_when_the_one_that_lost_a_match_is_let_go(log):
    jobs = FakeJobs(FakeMatches(), new_videos=5, renderer=[fails_match("renderer", CORRUPTED)])

    run = batches(log, jobs, videos=2, batch_size=2)

    assert jobs.scraped == [2, 1]
    assert jobs.matches.on_youtube() == [2, 3]
    assert run.notices == []


def test_run_batches_repairs_a_video_even_after_the_scraper_ran_out_of_new_ones(log):
    jobs = FakeJobs(FakeMatches(), new_videos=1, spare_matches=1, editor=[fails_match("editor", "Edit failed.")])

    run = batches(log, jobs, videos=2, batch_size=2)

    assert jobs.scraped == [2, 2]
    assert jobs.matches.on_youtube() == [1]
    assert [len(result.failed) for result in run.results] == [0, 0, 1, 0, 0]
    assert run.notices == [f"The run put 1 of 2 videos on YouTube: no more replays to make videos of: "
                           f"{found_line(1, 2)}"]


def test_run_batches_makes_up_for_a_video_youtube_could_not_process(log, caplog):
    def youtube_rejected_the_first(fake: FakeMatches) -> StepResult:
        fake.change_video(1, status=VideoStatus.FAILED, error="YouTube reports the video as rejected (duplicate)")
        return StepResult(1, "Failed: YouTube reports the video as rejected (duplicate). Marked as failed.")

    uploaded = succeeds("uploader")
    jobs = FakeJobs(FakeMatches(), new_videos=5, uploader=[uploaded, uploaded, youtube_rejected_the_first])

    run = batches(log, jobs, videos=2, batch_size=2)

    assert jobs.scraped == [2, 1]
    assert jobs.matches.video_statuses() == [VideoStatus.FAILED, VideoStatus.EDITED, VideoStatus.EDITED]
    assert (run.results[-1].done, [note.name for note in run.results[-1].failed]) == (2, ["1 (P1)"])
    assert caplog.messages[-1] == "Videos on YouTube: 2 of 2."
    assert run.notices == []


def test_run_batches_ends_below_the_videos_asked_for_when_the_scraper_runs_out_of_replays(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=2)

    run = batches(log, jobs, videos=5)

    ran_out = found_line(2, 5)
    assert jobs.scraped == [5]
    assert jobs.matches.on_youtube() == [1, 2]
    assert (f"The scraper found the replays of 2 of 5 videos, so the run asks it for no more: {ran_out}"
            in caplog.messages)
    assert caplog.messages[-3:] == [
        "Batch 2: 2 of 5 videos on YouTube so far.",
        "Nothing waits for any stage.",
        "Videos on YouTube: 2 of 5.",
    ]
    assert run.notices == [f"The run put 2 of 5 videos on YouTube: no more replays to make videos of: {ran_out}"]


def test_run_batches_still_finishes_what_earlier_runs_left_when_the_scraper_finds_nothing(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, RENDERED)))

    run = batches(log, jobs, videos=5)

    assert jobs.calls == ["cleaner", "scraper", "editor", "metadata", "uploader", "uploader", "cleaner"]
    assert jobs.scraped == [4]
    assert run.notices == [f"The run put 1 of 5 videos on YouTube: no more replays to make videos of: "
                           f"{found_line(0, 4)}"]


def test_run_batches_ends_after_the_scraper_when_it_found_nothing_and_nothing_waits_for_a_stage(log, caplog):
    matches = FakeMatches(video(RENDERED, status=VideoStatus.CLEANED), video(RENDERED, status=VideoStatus.FAILED),
                          video(DOWNLOADED, status=VideoStatus.WAITING_FOR_USER, error="OBS is not running."))
    jobs = FakeJobs(matches)

    run = batches(log, jobs, videos=5, user=FakeUser(Answer.NO))

    assert jobs.calls == ["cleaner", "scraper"]
    assert run.results == []
    assert run.notices == [f"The run put 0 of 5 videos on YouTube: no more replays to make videos of: "
                           f"{found_line(0, 5)}"]
    assert caplog.messages[-2:] == ["Nothing waits for any stage.", "Videos on YouTube: 0 of 5."]


def test_run_batches_ends_after_the_batch_that_set_a_video_aside_for_the_user(log):
    lost_focus = exits(JobExit.NEEDS_USER, "Rocket League lost the focus.")
    jobs = FakeJobs(FakeMatches(), new_videos=10, renderer=[*[succeeds("renderer")] * 3, lost_focus])

    run = batches(log, jobs, videos=10, batch_size=2)

    assert jobs.calls == [
        "cleaner",
        "scraper", *["downloader"] * 4, *["renderer"] * 4, "editor", "metadata", "uploader",
        "uploader", "cleaner",
    ]
    assert jobs.matches.video_statuses() == [VideoStatus.EDITED, VideoStatus.WAITING_FOR_USER]
    assert run.notices[-1] == "The run put 1 of 10 videos on YouTube: a video waits for you."


def test_run_batches_ends_after_the_batch_in_which_youtube_took_no_more_uploads(log):
    jobs = FakeJobs(FakeMatches(), new_videos=10,
                    uploader=[succeeds("uploader"), exits(JobExit.YOUTUBE_LIMIT, QUOTA)])

    run = batches(log, jobs, videos=10, batch_size=2)

    assert jobs.calls[-3:] == ["uploader", "uploader", "cleaner"]
    assert jobs.scraped == [2]
    assert run.notices == [
        f"Uploads paused: {QUOTA} The next run uploads what is left.",
        "The run put 1 of 10 videos on YouTube: uploads are paused.",
    ]


def test_run_batches_stops_after_cleaning_up_the_batch_in_which_the_renderer_failed_too_many_matches(log):
    rejected = fails_match("renderer", CORRUPTED)
    jobs = FakeJobs(FakeMatches(), new_videos=10, renderer=[*[succeeds("renderer")] * 2, rejected, rejected])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped, match=r"^the renderer failed 2 matches in a row\. Something other than the "
                                         r"matches may be at fault: see each one's error in the summary\.$"):
        run_batches(10, 5, run)

    assert jobs.calls[-5:] == ["editor", "metadata", "uploader", "uploader", "cleaner"]
    assert jobs.scraped == [5]
    assert jobs.matches.video_statuses() == [
        VideoStatus.EDITED, VideoStatus.INCOMPLETE, VideoStatus.INCOMPLETE, *[VideoStatus.ASSEMBLING] * 2]


def test_run_batches_stops_at_a_stage_that_stops_and_does_not_clean_at_the_end(log):
    jobs = FakeJobs(FakeMatches(video(READY, READY)), renderer=[exits(1)])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped):
        run_batches(5, 5, run)

    assert jobs.calls == ["cleaner", "scraper", "downloader", "downloader", "renderer"]
    assert [result.stage for result in run.results] == list(STAGES[:2])
    assert run.results[0].done == 2


def test_run_batches_stops_when_the_scraper_fails(log):
    jobs = FakeJobs(FakeMatches(video(READY, READY)), scraper=[exits(1)])

    with pytest.raises(RunStopped, match=r"^scraper exited with code 1\. It printed nothing\.$"):
        batches(log, jobs, videos=5)

    assert jobs.calls == ["cleaner", "scraper"]


def test_run_batches_first_marks_the_videos_youtube_processed_and_cleans_them(log):
    matches = FakeMatches(uploaded_to_youtube(), video(READY, READY))

    def youtube_processed(fake: FakeMatches) -> StepResult:
        fake.change_video(1, status=VideoStatus.UPLOADED)
        return StepResult(0)

    jobs = FakeJobs(matches, uploader=[youtube_processed])

    batches(log, jobs, videos=1)

    assert jobs.calls == [
        "uploader", "cleaner",
        "downloader", "downloader", "renderer", "renderer", "editor", "metadata", "uploader",
        "uploader", "cleaner",
    ]
    assert matches.video_statuses() == [VideoStatus.UPLOADED, VideoStatus.EDITED]


def test_run_batches_stops_before_scraping_when_the_first_clean_fails(log):
    jobs = FakeJobs(FakeMatches(video(RENDERED, status=VideoStatus.UPLOADED)), cleaner=[exits(1)])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped, match=r"^cleaner exited with code 1\. It printed nothing\.$"):
        run_batches(5, 5, run)

    assert jobs.calls == ["cleaner"]
    assert run.results == []


def test_run_batches_stops_before_cleaning_when_the_first_youtube_check_fails(log):
    jobs = FakeJobs(FakeMatches(uploaded_to_youtube()), uploader=[exits(1)])

    with pytest.raises(RunStopped, match=r"^uploader exited with code 1\. It printed nothing\.$"):
        batches(log, jobs, videos=5)

    assert jobs.calls == ["uploader"]


def settings_with(**sections) -> dict:
    """The example settings, as read from settings.toml, with the settings in `sections` changed."""
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    for section, changes in sections.items():
        raw[section].update(changes)
    return raw


def test_run_settings_takes_the_videos_argument_over_the_video_count_setting():
    settings, videos = run_settings(settings_with(run={"video_count": 3}), "12")

    assert videos == 12
    assert settings.run.video_count == 3


def test_run_settings_takes_the_video_count_setting_without_the_videos_argument():
    assert run_settings(settings_with(run={"video_count": 3}), None)[1] == 3


@pytest.mark.parametrize("argument", ["0", "ten", "-1"])
def test_run_settings_refuses_videos_that_are_not_a_whole_number_of_1_or_more(argument):
    with pytest.raises(SettingsError) as refused:
        run_settings(EXAMPLE_SETTINGS, argument)

    assert refused.value.problems == (f"--videos must be a whole number of 1 or more, not {argument!r}.",)


def test_run_pipeline_stops_before_any_step_listing_every_invalid_setting(log, caplog):
    raw = settings_with(run={"batch_size": 0}, editor={"crf": 60})
    del raw["uploader"]["slots"]
    jobs = FakeJobs(FakeMatches())
    run = fake_run(log, jobs)

    assert run_pipeline(run, raw, "many") is False

    assert jobs.calls == []
    assert run.environ == {}
    assert run.notices == [
        "The run stopped: 4 settings are invalid. Fix each one, then try again.",
        "Invalid setting: run.batch_size in settings.toml: Input should be greater than or equal to 1.",
        "Invalid setting: editor.crf in settings.toml: Input should be less than or equal to 51.",
        "Invalid setting: uploader.slots in settings.toml: missing. Copy it from settings.example.toml.",
        "Invalid setting: --videos must be a whole number of 1 or more, not 'many'.",
    ]
    assert caplog.messages[-1] == "Run stopped: 4 settings are invalid. Fix each one, then try again."


def test_run_pipeline_stops_before_any_step_while_env_holds_a_key_settings_toml_replaced(log):
    jobs = FakeJobs(FakeMatches())
    run = fake_run(log, jobs)
    run.dotenv_keys = ("BALLCHASING_API_TOKEN", "RENDERS_HOST_DIR", "POSTGRES_HOST_PORT")

    assert run_pipeline(run, EXAMPLE_SETTINGS, None) is False

    assert jobs.calls == []
    assert run.notices == [
        "The run stopped: 1 setting is invalid. Fix it, then try again.",
        "Invalid setting: RENDERS_HOST_DIR in .env is no longer read: set folders.renders in settings.toml instead. "
        "Remove it from .env.",
    ]


def test_run_pipeline_takes_the_run_settings_and_passes_the_jobs_theirs(log):
    raw = settings_with(run={"batch_size": 2, "answer_timeout_minutes": 1}, editor={"crf": 18})
    jobs = FakeJobs(FakeMatches())
    run = fake_run(log, jobs)

    assert run_pipeline(run, raw, None, check_only=True) is True

    assert run.settings.batch_size == 2
    assert run.settings.answer_timeout == timedelta(minutes=1)
    assert json.loads(run.environ["EDITOR_SETTINGS"])["editor"]["crf"] == 18
    assert run.environ["RENDERS_HOST_DIR"] == str(REPO_DIR / "data" / "renders")


START_CALLS = ["docker", "db", "migrate"]
LLM_CALLS = ["ollama", "model"]
CHECKED = [*LLM_CALLS, *(f"{job} {CHECK}" for job in
                         ("scraper", "downloader", "renderer", "editor", "metadata", "uploader", "cleaner"))]
OBS_CLOSED = "Cannot connect to OBS on port 4455. Is OBS open?"


def test_run_pipeline_makes_sure_everything_is_ready_before_the_clean_up(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=1)
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is True

    assert jobs.calls[:len(START_CALLS) + len(CHECKED) + 2] == [*START_CALLS, *CHECKED, "cleaner", "scraper"]
    ready = caplog.messages.index("Everything is ready to run.")
    assert ready < caplog.messages.index(f"Putting 1 video on YouTube, in batches of up to {SETTINGS.run.batch_size}.")
    assert run.notices == []


def test_run_pipeline_does_not_start_the_run_until_every_check_passes(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=1, checks={"renderer": [exits(JobExit.NEEDS_USER, OBS_CLOSED)]})
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is False

    assert jobs.calls == [*START_CALLS, *CHECKED]
    assert run.notices == [
        "The run stopped: 1 check failed. Fix what it says, then try again.",
        f"Not ready: renderer exited with code 79: {OBS_CLOSED}",
    ]
    assert caplog.messages[-1] == "Run stopped: 1 check failed. Fix what it says, then try again."


def test_run_pipeline_checks_nothing_else_when_docker_is_not_running(log):
    jobs = FakeJobs(FakeMatches(), docker=[exits(1, "error during connect")])
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is False

    assert jobs.calls == ["docker"]
    assert run.notices == ["The run stopped: Docker is not running. Start Docker Desktop, then try again. Docker "
                           "says: error during connect"]


def test_run_pipeline_leaves_the_jobs_to_another_run_in_progress_without_checking_them(log, caplog):
    jobs = FakeJobs(FakeMatches(locked=True))
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is True

    assert jobs.calls == START_CALLS
    assert caplog.messages[-1] == "Another orchestrator run is in progress, so this one leaves the jobs to it."


def test_run_pipeline_check_only_makes_sure_everything_is_ready_and_runs_no_job(log, caplog):
    jobs = FakeJobs(FakeMatches(), new_videos=5)
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, None, check_only=True) is True

    assert jobs.calls == [*START_CALLS, *CHECKED]
    assert run.results == []
    assert run.notices == []
    assert caplog.messages[-1] == "Everything is ready to run."


def test_run_pipeline_check_only_lists_what_is_not_ready(log, caplog):
    jobs = FakeJobs(FakeMatches(), checks={"renderer": [exits(JobExit.NEEDS_USER, OBS_CLOSED)]})
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, None, check_only=True) is False

    assert run.notices == [
        "The check stopped: 1 check failed. Fix what it says, then try again.",
        f"Not ready: renderer exited with code 79: {OBS_CLOSED}",
    ]
    assert caplog.messages[-1] == "Check stopped: 1 check failed. Fix what it says, then try again."


def test_run_pipeline_goes_on_without_the_llm_but_a_check_does_not_pass(log):
    for check_only, passes in [(False, True), (True, False)]:
        jobs = FakeJobs(FakeMatches(), new_videos=1, ollama=[exits(1, "no GPU")])
        run = fake_run(log, jobs)

        assert run_pipeline(run, EXAMPLE_SETTINGS, "1", check_only) is passes

        assert "ollama exited with code 1: no GPU" in run.notices[-1]


def test_run_pipeline_check_only_does_not_check_while_another_run_is_in_progress(log):
    jobs = FakeJobs(FakeMatches(locked=True))
    run = fake_run(log, jobs)

    assert run_pipeline(run, EXAMPLE_SETTINGS, None, check_only=True) is False

    assert jobs.calls == START_CALLS
    assert run.notices == ["The check stopped: another orchestrator run is in progress. Checking now would get in its "
                           "way, such as by finding OBS recording."]


def tracked_run(log, jobs: FakeJobs, path) -> tuple[Run, list]:
    """A run of the fake jobs that keeps its status in `path`, and the name of each step it runs with the status the
    UI reads as it starts."""
    seen = []

    def observed(step, step_log):
        seen.append((step.name, read_status(path)))
        return jobs(step, step_log)

    run = fake_run(log, jobs)
    run.progress = Progress(path, log)
    run.execute = run.progress.track_steps(observed)
    return run, seen


def test_run_pipeline_keeps_the_status_for_the_ui_while_it_holds_the_run_lock(log, tmp_path):
    path = status_file(tmp_path)
    run, seen = tracked_run(log, FakeJobs(FakeMatches(), new_videos=1), path)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is True

    assert seen[:len(START_CALLS)] == [(name, None) for name in START_CALLS]
    name, first = seen[len(START_CALLS)]
    assert (name, first.mode, first.videos, first.videos_made, first.batch, first.step) == (
        "ollama", "run", 1, 0, None, "Starting Ollama")
    name, last = seen[-1]
    assert (name, last.batch, last.videos_made, last.step) == (
        "cleaner", 1, 1, "Cleaning the files that are no longer needed")
    assert not path.exists()


def test_run_pipeline_removes_the_status_when_the_run_stops(log, tmp_path):
    path = status_file(tmp_path)
    jobs = FakeJobs(FakeMatches(), checks={"renderer": [exits(JobExit.NEEDS_USER, OBS_CLOSED)]})
    run, seen = tracked_run(log, jobs, path)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is False

    assert seen[-1][1].step == "Checking the cleaner"
    assert not path.exists()


def test_run_pipeline_leaves_the_status_of_another_run_in_progress_alone(log, tmp_path):
    path = status_file(tmp_path)
    path.write_text("another run's status", encoding="utf-8")
    run, seen = tracked_run(log, FakeJobs(FakeMatches(locked=True)), path)

    assert run_pipeline(run, EXAMPLE_SETTINGS, "1") is True

    assert path.read_text(encoding="utf-8") == "another run's status"


@pytest.mark.parametrize(("check_only", "mode"), [(False, "job"), (True, "check")])
def test_run_one_job_says_in_the_status_which_job_it_runs(log, tmp_path, check_only, mode):
    path = status_file(tmp_path)
    run, seen = tracked_run(log, FakeJobs(FakeMatches()), path)

    assert run_one_job(run, EXAMPLE_SETTINGS, job_run_step("editor", None, check_only), check_only) is True

    name, during = seen[-1]
    assert (name, during.mode, during.job, during.videos) == ("editor", mode, "editor", None)
    assert not path.exists()


def waiting_videos(count: int) -> FakeMatches:
    return FakeMatches(*(video(DOWNLOADED, DOWNLOADED, status=VideoStatus.WAITING_FOR_USER,
                               error=f"OBS is not running ({number}).") for number in range(1, count + 1)))


def test_ask_about_waiting_asks_nothing_when_no_video_waits(log):
    user = FakeUser()

    ask_about_waiting(fake_run(log, FakeJobs(FakeMatches(video(DOWNLOADED))), user=user))

    assert user.questions == []


def test_ask_about_waiting_puts_the_videos_back_in_line_when_the_user_says_yes(log, caplog):
    matches = waiting_videos(2)
    user = FakeUser(Answer.YES)
    run = fake_run(log, FakeJobs(matches), user=user)

    ask_about_waiting(run)

    [(question, buttons)] = user.questions
    assert question.startswith("Earlier runs set 2 videos aside until you fix what is wrong:\n\n"
                               "Video 1 (P1): OBS is not running (1).\nVideo 2 (P2): OBS is not running (2).\n\n")
    assert buttons == Buttons.YES_NO
    assert matches.video_statuses() == [VideoStatus.ASSEMBLING, VideoStatus.ASSEMBLING]
    assert [row.error for row in matches.videos.values()] == [None, None]
    assert "Put 2 videos back in line, as you chose." in caplog.messages
    assert run.notices == []


def test_ask_about_waiting_leaves_the_videos_waiting_when_the_user_says_no(log, caplog):
    matches = waiting_videos(1)
    run = fake_run(log, FakeJobs(matches), user=FakeUser(Answer.NO))

    ask_about_waiting(run)

    assert matches.video_statuses() == [VideoStatus.WAITING_FOR_USER]
    assert "Left the 1 video waiting for you, as you chose." in caplog.messages
    assert run.notices == []


def test_ask_about_waiting_leaves_the_videos_waiting_and_tells_at_the_end_when_nobody_answers(log, caplog):
    matches = waiting_videos(1)
    run = fake_run(log, FakeJobs(matches))

    ask_about_waiting(run)

    assert matches.video_statuses() == [VideoStatus.WAITING_FOR_USER]
    assert "Left the 1 video waiting for you: nobody answered within 5 min." in caplog.messages
    assert run.notices == ["1 video still waiting for you. The next run asks you again."]


def test_ask_about_waiting_lists_only_the_first_videos(log):
    user = FakeUser(Answer.NO)

    ask_about_waiting(fake_run(log, FakeJobs(waiting_videos(WAITING_LISTED + 2)), user=user))

    [(question, _)] = user.questions
    assert question.count("OBS is not running") == WAITING_LISTED
    assert "\n...and 2 more.\n\n" in question


def test_run_batches_asks_about_the_waiting_videos_after_cleaning_and_renders_them_first(log):
    matches = FakeMatches(
        video(DOWNLOADED, status=VideoStatus.WAITING_FOR_USER, error="OBS is not running."), video(DOWNLOADED))
    jobs = FakeJobs(matches)
    user = FakeUser(Answer.YES)

    batches(log, jobs, videos=1, batch_size=1, user=user)

    assert jobs.calls[:2] == ["cleaner", "renderer"]
    assert len(user.questions) == 1
    assert matches.on_youtube() == [1]
    assert matches.statuses_of(2) == [DOWNLOADED]


QUOTA = "YouTube API error: 403 quotaExceeded: Quota exceeded."


def test_run_batches_skips_the_uploads_but_still_cleans_when_youtube_takes_no_more_from_the_start(log, caplog):
    matches = FakeMatches(uploaded_to_youtube(), video(RENDERED, RENDERED))
    jobs = FakeJobs(matches, uploader=[exits(JobExit.YOUTUBE_LIMIT, QUOTA)])

    run = batches(log, jobs, videos=5)

    assert jobs.calls == ["uploader", "cleaner", "scraper", "editor", "metadata", "cleaner"]
    assert matches.videos[2].status == VideoStatus.EDITED and matches.videos[2].titled
    assert run.uploads_paused == QUOTA
    assert run.results[-1].stage is UPLOAD and run.results[-1].done == 0
    assert "Skipping the uploads: they are paused for this run." in caplog.messages
    assert run.notices[-1] == "The run put 0 of 5 videos on YouTube: uploads are paused."


def test_run_batches_skips_the_last_youtube_check_but_still_cleans_when_youtube_takes_no_more_uploads(log):
    matches = FakeMatches(edited(titled=True))
    jobs = FakeJobs(matches, uploader=[exits(JobExit.YOUTUBE_LIMIT, QUOTA)])

    run = batches(log, jobs, videos=5)

    assert jobs.calls == ["cleaner", "scraper", "uploader", "cleaner"]
    assert run.uploads_paused == QUOTA


def test_run_stopped_logs_why_and_tells_it_first(log, caplog):
    run = fake_run(log, FakeJobs(FakeMatches()))
    run.notices.append("The run put 0 of 5 videos on YouTube: uploads are paused.")

    assert run_stopped(run, "downloader failed with a temporary error 4 times in a row: timed out") is False

    assert caplog.messages == ["Run stopped: downloader failed with a temporary error 4 times in a row: timed out"]
    assert run.notices == [
        "The run stopped: downloader failed with a temporary error 4 times in a row: timed out",
        "The run put 0 of 5 videos on YouTube: uploads are paused.",
    ]


def test_tell_notices_shows_every_notice_and_the_log_file(log, tmp_path):
    told = []
    run = fake_run(log, FakeJobs(FakeMatches()), told=told)
    run.notices.extend(["The run stopped: DB error: connection refused", f"Uploads paused: {QUOTA}"])

    tell_notices(run, log_file(tmp_path, DAY))

    assert told == [f"The run stopped: DB error: connection refused\n\nUploads paused: {QUOTA}\n\n"
                    f"The log: {tmp_path / 'orchestrator-2026-12-05.log'}"]


def test_tell_notices_shows_nothing_when_nothing_needs_the_user(log, tmp_path):
    told = []

    tell_notices(fake_run(log, FakeJobs(FakeMatches()), told=told), log_file(tmp_path, DAY))

    assert told == []


def test_tell_notices_logs_when_the_pop_up_cannot_be_shown(log, caplog, tmp_path):
    def broken(text: str) -> None:
        raise FileNotFoundError("no python.exe")

    run = fake_run(log, FakeJobs(FakeMatches()))
    run.tell = broken
    run.notices.append(f"Uploads paused: {QUOTA}")

    tell_notices(run, log_file(tmp_path, DAY))

    assert caplog.messages == ["Could not show what needs you in a pop-up: no python.exe"]


def test_run_result_says_how_the_run_ended_what_it_tells_and_what_failed(log):
    jobs = FakeJobs(FakeMatches(), new_videos=5, renderer=[fails_match("renderer", CORRUPTED)])
    run = batches(log, jobs, videos=1, batch_size=1)
    run.notices.append(f"Uploads paused: {QUOTA}")
    failed_id = jobs.matches.matches[1].ballchasing_id

    assert run_result(run, True) == RunResult(
        succeeded=True, notices=[f"Uploads paused: {QUOTA}"],
        failed=[f"Failed in the renderer: {failed_id} of video 1 (P1): {CORRUPTED}"])


def test_save_result_writes_the_result_for_the_ui(tmp_path):
    path = tmp_path / "result.json"

    save_result(path, RunResult(succeeded=False, notices=["The check stopped: 1 check failed."]))

    assert read_result(path) == RunResult(succeeded=False, notices=["The check stopped: 1 check failed."])


def test_save_result_says_when_it_cannot_write_the_result(tmp_path, capsys):
    path = tmp_path / "missing" / "result.json"

    save_result(path, RunResult(succeeded=True))

    assert capsys.readouterr().err.startswith(f"Could not write the result to {path}: ")


def test_stop_without_log_says_why_in_the_result_too(tmp_path, capsys):
    path = tmp_path / "result.json"

    with pytest.raises(SystemExit) as exited:
        stop_without_log("settings.toml is not valid TOML: line 2.", "check", pop_up=False, result=path)

    assert exited.value.code == 1
    assert capsys.readouterr().err == "The check stopped: settings.toml is not valid TOML: line 2.\n"
    assert read_result(path) == RunResult(succeeded=False,
                                          notices=["The check stopped: settings.toml is not valid TOML: line 2."])


def test_the_jobs_are_every_job_in_the_order_of_the_pipeline():
    assert JOBS == ("scraper", "downloader", "renderer", "editor", "metadata", "uploader", "cleaner", "shorts",
                    "shorts_metadata", "shorts_upload", "top_record", "top_edit", "top_metadata", "top_upload",
                    "top")


@pytest.mark.parametrize("job", ["downloader", "editor", "metadata", "uploader", "cleaner", "shorts",
                                 "shorts_metadata", "shorts_upload"])
def test_run_one_job_starts_as_a_run_does_then_runs_only_that_job_once(log, caplog, job):
    jobs = FakeJobs(FakeMatches(video(READY)))
    run = fake_run(log, jobs)

    assert run_one_job(run, EXAMPLE_SETTINGS, job_run_step(job, None, False)) is True

    assert jobs.calls == [*START_CALLS, *(LLM_CALLS if job in ("metadata", "shorts_metadata") else []), job]
    assert run.environ["EDITOR_SETTINGS"]
    assert run.notices == []
    assert not any("Not ready" in message or "Everything is ready" in message for message in caplog.messages)


def test_run_one_job_runs_the_scraper_for_the_count_given(log):
    jobs = FakeJobs(FakeMatches(), new_videos=5)

    assert run_one_job(fake_run(log, jobs), EXAMPLE_SETTINGS, job_run_step("scraper", 2, False)) is True

    assert jobs.calls == [*START_CALLS, "scraper"]
    assert jobs.scraped == [2]


def test_run_one_job_with_check_runs_only_that_job_s_check(log, caplog):
    jobs = FakeJobs(FakeMatches())

    assert run_one_job(fake_run(log, jobs), EXAMPLE_SETTINGS, job_run_step("editor", None, True), True) is True

    assert jobs.calls == [*START_CALLS, f"editor {CHECK}"]
    assert "Checking the editor." in caplog.messages


def test_run_one_job_runs_the_metadata_job_without_the_llm_but_its_check_does_not_pass(log):
    for check_only, passes, calls in [(False, True, ["ollama", "metadata"]), (True, False, ["ollama"])]:
        jobs = FakeJobs(FakeMatches(), ollama=[exits(1, "no GPU")])
        step = job_run_step("metadata", None, check_only)

        assert run_one_job(fake_run(log, jobs), EXAMPLE_SETTINGS, step, check_only) is passes

        assert jobs.calls == [*START_CALLS, *calls]


def test_run_one_job_says_how_the_job_failed_without_trying_it_again(log, caplog):
    jobs = FakeJobs(FakeMatches(video(RENDERED)),
                    editor=[exits(JobExit.TEMPORARY, "Headless Chromium could not draw the overlays.")])
    run = fake_run(log, jobs)

    assert run_one_job(run, EXAMPLE_SETTINGS, job_run_step("editor", None, False)) is False

    assert jobs.calls == [*START_CALLS, "editor"]
    stopped = "editor exited with code 75: Headless Chromium could not draw the overlays."
    assert run.notices == [f"The job stopped: {stopped}"]
    assert caplog.messages[-1] == f"Job stopped: {stopped}"


def test_run_one_job_runs_nothing_while_another_run_is_in_progress(log):
    jobs = FakeJobs(FakeMatches(locked=True))
    run = fake_run(log, jobs)

    assert run_one_job(run, EXAMPLE_SETTINGS, job_run_step("cleaner", None, False)) is False

    assert jobs.calls == START_CALLS
    assert run.notices == ["The job stopped: another orchestrator run is in progress. Running a job now would get in "
                           "its way."]


def test_run_one_job_runs_nothing_with_an_invalid_setting(log):
    jobs = FakeJobs(FakeMatches())
    run = fake_run(log, jobs)

    assert run_one_job(run, settings_with(editor={"crf": 60}), job_run_step("editor", None, False)) is False

    assert jobs.calls == []
    assert run.notices[0] == "The job stopped: 1 setting is invalid. Fix it, then try again."


def test_job_run_step_describes_a_stage_job_s_run_for_the_next_match_or_video():
    assert job_run_step("downloader", None, False).description == "Downloading the next match"
    assert job_run_step("metadata", None, False).description == "Making the thumbnail and title for the next video"
    assert job_run_step("renderer", None, True).command[-1] == CHECK


@pytest.mark.parametrize(("job", "service", "script"), [
    ("shorts", "editor", "edit_video.py"), ("shorts_metadata", "metadata", "create_metadata.py"),
    ("shorts_upload", "uploader", "upload_video.py"),
])
def test_the_shorts_jobs_run_their_job_for_the_shorts_only(job, service, script):
    step, check = job_run_step(job, None, False), job_run_step(job, None, True)

    assert (step.name, step.folder) == (job, REPO_DIR / service)
    assert step.command[-4:] == (service, "python", script, "--shorts-only")
    assert check.command[-5:] == (service, "python", script, "--shorts-only", CHECK)


def test_the_top_record_job_runs_the_renderer_s_own_script_for_the_tops():
    step, check = job_run_step("top_record", None, False), job_run_step("top_record", None, True)

    assert (step.name, step.folder, step.command[-1]) == ("top_record", REPO_DIR / "renderer", "render_top.py")
    assert (check.name, check.command[-2:]) == ("top_record", ("render_top.py", CHECK))


def test_the_top_edit_job_runs_the_editor_s_own_script_for_the_tops():
    step, check = job_run_step("top_edit", None, False), job_run_step("top_edit", None, True)

    assert (step.name, step.folder) == ("top_edit", REPO_DIR / "editor")
    assert step.command[-3:] == ("editor", "python", "edit_top.py")
    assert (check.name, check.command[-3:]) == ("top_edit", ("python", "edit_top.py", CHECK))


def test_the_top_metadata_job_runs_the_metadata_job_s_own_script_for_the_tops():
    step, check = job_run_step("top_metadata", None, False), job_run_step("top_metadata", None, True)

    assert (step.name, step.folder) == ("top_metadata", REPO_DIR / "metadata")
    assert step.command[-3:] == ("metadata", "python", "top_metadata.py")
    assert (check.name, check.command[-3:]) == ("top_metadata", ("python", "top_metadata.py", CHECK))


def test_the_top_upload_job_runs_the_uploader_s_own_script_for_the_tops():
    step, check = job_run_step("top_upload", None, False), job_run_step("top_upload", None, True)

    assert (step.name, step.folder) == ("top_upload", REPO_DIR / "uploader")
    assert step.command[-3:] == ("uploader", "python", "upload_top.py")
    assert (check.name, check.command[-3:]) == ("top_upload", ("python", "upload_top.py", CHECK))


def test_the_checks_of_a_run_leave_out_the_jobs_of_the_shorts_and_the_tops():
    assert not ({"shorts", "shorts_metadata", "shorts_upload", "top_record", "top_edit", "top_metadata",
                 "top_upload"}
                & {step.name for step in CHECKS})


def test_parse_arguments_reads_a_job_and_the_scraper_s_count():
    arguments = parse_arguments(["--job", "scraper", "--count", "3"])

    assert (arguments.job, arguments.count, arguments.check) == ("scraper", 3, False)
    assert parse_arguments(["--job", "scraper", "--check"]).count is None


def test_parse_arguments_reads_the_result_file_for_the_ui(tmp_path):
    assert parse_arguments(["--check", "--result", str(tmp_path / "result.json")]).result == tmp_path / "result.json"
    assert parse_arguments([]).result is None


@pytest.mark.parametrize(("argv", "error"), [
    (["--job", "scraper"], "--job scraper needs --count N, how many videos to find replays for."),
    (["--job", "scraper", "--count", "0"], "--count must be a whole number of 1 or more, not '0'."),
    (["--job", "editor", "--count", "3"], "--count only goes with --job scraper, without --check."),
    (["--job", "scraper", "--check", "--count", "3"], "--count only goes with --job scraper, without --check."),
    (["--count", "3"], "--count only goes with --job scraper, without --check."),
    (["--job", "editor", "--videos", "3"], "--videos is for a run of the pipeline, not for --job."),
    (["--job", "obs"], "argument --job: invalid choice: 'obs'"),
])
def test_parse_arguments_refuses_arguments_that_do_not_go_together(capsys, argv, error):
    with pytest.raises(SystemExit) as exited:
        parse_arguments(argv)

    assert exited.value.code == 2
    assert error in capsys.readouterr().err
