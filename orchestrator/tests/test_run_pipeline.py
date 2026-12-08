import re
from datetime import date

import pytest

from autohighlights_common.matches import MatchStatus

from fakes import FakeJobs, FakeMatches, exits, match
from run_pipeline import STAGES, log_file, open_log, run_batch
from stages import StageResult
from steps import RunStopped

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


def test_run_batch_cleans_scrapes_takes_each_match_through_every_job_then_checks_youtube_and_cleans(log):
    matches = FakeMatches(match(MatchStatus.READY), match(MatchStatus.READY), match(MatchStatus.READY))
    jobs = FakeJobs(matches)
    results: list[StageResult] = []

    run_batch(2, log, results, matches, jobs)

    assert jobs.calls == [
        "cleaner",
        "scraper",
        "downloader", "downloader",
        "renderer", "renderer",
        "editor", "editor",
        "metadata", "metadata",
        "uploader", "uploader",
        "uploader",
        "cleaner",
    ]
    assert [row.thumbnail_set for row in matches.rows.values()] == [True, True, False]
    assert [(result.stage, result.done) for result in results] == [(stage, 2) for stage in STAGES]


def test_run_batch_runs_each_stage_on_what_waits_for_it_even_when_earlier_stages_had_nothing(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.RENDERED)))

    run_batch(5, log, [], jobs.matches, jobs)

    assert jobs.calls == ["cleaner", "scraper", "editor", "metadata", "uploader", "uploader", "cleaner"]


def test_run_batch_stops_at_a_stage_that_stops_and_does_not_clean_at_the_end(log):
    matches = FakeMatches(match(MatchStatus.READY))
    jobs = FakeJobs(matches, renderer=[exits(1)])
    results: list[StageResult] = []

    with pytest.raises(RunStopped):
        run_batch(5, log, results, matches, jobs)

    assert jobs.calls == ["cleaner", "scraper", "downloader", "renderer"]
    assert [result.stage for result in results] == list(STAGES[:2])
    assert results[0].done == 1


def test_run_batch_stops_when_the_scraper_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.READY)), scraper=[exits(1)])

    with pytest.raises(RunStopped, match=r"^scraper exited with code 1\.$"):
        run_batch(5, log, [], jobs.matches, jobs)

    assert jobs.calls == ["cleaner", "scraper"]


def test_run_batch_first_marks_the_videos_youtube_processed_and_cleans_them(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True), match(MatchStatus.READY))

    def youtube_processed(fake: FakeMatches) -> int:
        fake.change(1, status=MatchStatus.UPLOADED)
        return 0

    jobs = FakeJobs(matches, uploader=[youtube_processed])

    run_batch(5, log, [], matches, jobs)

    assert jobs.calls == [
        "uploader", "cleaner",
        "scraper", "downloader", "renderer", "editor", "metadata", "uploader",
        "uploader", "cleaner",
    ]
    assert matches.statuses() == [MatchStatus.UPLOADED, MatchStatus.EDITED]


def test_run_batch_stops_before_scraping_when_the_first_clean_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.UPLOADED)), cleaner=[exits(1)])
    results: list[StageResult] = []

    with pytest.raises(RunStopped, match=r"^cleaner exited with code 1\.$"):
        run_batch(5, log, results, jobs.matches, jobs)

    assert jobs.calls == ["cleaner"]
    assert results == []


def test_run_batch_stops_before_cleaning_when_the_first_youtube_check_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True)), uploader=[exits(1)])

    with pytest.raises(RunStopped, match=r"^uploader exited with code 1\. Its output above says why\.$"):
        run_batch(5, log, [], jobs.matches, jobs)

    assert jobs.calls == ["uploader"]
