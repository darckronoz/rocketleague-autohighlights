import re
from datetime import date

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchStatus

from fakes import FakeJobs, FakeMatches, FakeUser, exits, fake_run, match, scrapes
from popups import Answer, Buttons
from run_pipeline import (
    STAGES,
    UPLOAD,
    WAITING_LISTED,
    ask_about_waiting,
    log_file,
    open_log,
    run_batch,
    run_stopped,
    tell_notices,
)
from steps import RunStopped, StepResult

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


def test_each_stage_counts_the_matches_its_job_takes():
    matches = FakeMatches(
        match(MatchStatus.READY),
        match(MatchStatus.DOWNLOADED),
        match(MatchStatus.DOWNLOADED),
        match(MatchStatus.EDITED),
        match(MatchStatus.EDITED, titled=True),
        match(MatchStatus.EDITED, titled=True, thumbnail_set=True),
        match(MatchStatus.WAITING_FOR_USER),
        match(MatchStatus.FAILED),
        match(MatchStatus.UPLOADED),
    )

    assert [stage.queue.count(matches) for stage in STAGES] == [1, 2, 0, 1, 1]


def test_run_batch_cleans_scrapes_takes_each_match_through_every_job_then_checks_youtube_and_cleans(log):
    matches = FakeMatches(match(MatchStatus.READY), match(MatchStatus.READY), match(MatchStatus.READY))
    jobs = FakeJobs(matches)
    run = fake_run(log, jobs)

    run_batch(2, run)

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
    assert [(result.stage, result.done) for result in run.results] == [(stage, 2) for stage in STAGES]


def test_run_batch_runs_each_stage_on_what_waits_for_it_even_when_earlier_stages_had_nothing(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.RENDERED)))

    run_batch(5, fake_run(log, jobs))

    assert jobs.calls == ["cleaner", "scraper", "editor", "metadata", "uploader", "uploader", "cleaner"]


def test_run_batch_stops_at_a_stage_that_stops_and_does_not_clean_at_the_end(log):
    matches = FakeMatches(match(MatchStatus.READY))
    jobs = FakeJobs(matches, renderer=[exits(1)])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped):
        run_batch(5, run)

    assert jobs.calls == ["cleaner", "scraper", "downloader", "renderer"]
    assert [result.stage for result in run.results] == list(STAGES[:2])
    assert run.results[0].done == 1


def test_run_batch_stops_when_the_scraper_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.READY)), scraper=[exits(1)])

    with pytest.raises(RunStopped, match=r"^scraper exited with code 1\. It printed nothing\.$"):
        run_batch(5, fake_run(log, jobs))

    assert jobs.calls == ["cleaner", "scraper"]


def test_run_batch_first_marks_the_videos_youtube_processed_and_cleans_them(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True), match(MatchStatus.READY))

    def youtube_processed(fake: FakeMatches) -> StepResult:
        fake.change(1, status=MatchStatus.UPLOADED)
        return StepResult(0)

    jobs = FakeJobs(matches, uploader=[youtube_processed])

    run_batch(5, fake_run(log, jobs))

    assert jobs.calls == [
        "uploader", "cleaner",
        "scraper", "downloader", "renderer", "editor", "metadata", "uploader",
        "uploader", "cleaner",
    ]
    assert matches.statuses() == [MatchStatus.UPLOADED, MatchStatus.EDITED]


def test_run_batch_stops_before_scraping_when_the_first_clean_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.UPLOADED)), cleaner=[exits(1)])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped, match=r"^cleaner exited with code 1\. It printed nothing\.$"):
        run_batch(5, run)

    assert jobs.calls == ["cleaner"]
    assert run.results == []


def test_run_batch_stops_before_cleaning_when_the_first_youtube_check_fails(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True)), uploader=[exits(1)])

    with pytest.raises(RunStopped, match=r"^uploader exited with code 1\. It printed nothing\.$"):
        run_batch(5, fake_run(log, jobs))

    assert jobs.calls == ["uploader"]


def waiting_matches(count: int) -> FakeMatches:
    matches = FakeMatches(*(match(MatchStatus.DOWNLOADED) for _ in range(count)))
    for match_id in matches.rows:
        matches.wait_for_user(match_id, f"OBS is not running ({match_id}).")
    return matches


def test_ask_about_waiting_asks_nothing_when_no_match_waits(log):
    user = FakeUser()

    ask_about_waiting(fake_run(log, FakeJobs(FakeMatches(match(MatchStatus.DOWNLOADED))), user=user))

    assert user.questions == []


def test_ask_about_waiting_puts_the_matches_back_in_line_when_the_user_says_yes(log, caplog):
    matches = waiting_matches(2)
    user = FakeUser(Answer.YES)
    run = fake_run(log, FakeJobs(matches), user=user)

    ask_about_waiting(run)

    first, second = matches.rows[1].ballchasing_id, matches.rows[2].ballchasing_id
    [(question, buttons)] = user.questions
    assert question.startswith(f"Earlier runs set 2 matches aside until you fix what is wrong:\n\n"
                               f"{first}: OBS is not running (1).\n{second}: OBS is not running (2).\n\n")
    assert buttons == Buttons.YES_NO
    assert matches.statuses() == [MatchStatus.DOWNLOADED, MatchStatus.DOWNLOADED]
    assert [row.error for row in matches.rows.values()] == [None, None]
    assert "Put 2 matches back in line, as you chose." in caplog.messages
    assert run.notices == []


def test_ask_about_waiting_leaves_the_matches_waiting_when_the_user_says_no(log, caplog):
    matches = waiting_matches(1)
    run = fake_run(log, FakeJobs(matches), user=FakeUser(Answer.NO))

    ask_about_waiting(run)

    assert matches.statuses() == [MatchStatus.WAITING_FOR_USER]
    assert "Left the 1 match waiting for you, as you chose." in caplog.messages
    assert run.notices == []


def test_ask_about_waiting_leaves_the_matches_waiting_and_tells_at_the_end_when_nobody_answers(log, caplog):
    matches = waiting_matches(1)
    run = fake_run(log, FakeJobs(matches))

    ask_about_waiting(run)

    assert matches.statuses() == [MatchStatus.WAITING_FOR_USER]
    assert "Left the 1 match waiting for you: nobody answered within 5 min." in caplog.messages
    assert run.notices == ["1 match still waiting for you. The next run asks you again."]


def test_ask_about_waiting_lists_only_the_first_matches(log):
    user = FakeUser(Answer.NO)

    ask_about_waiting(fake_run(log, FakeJobs(waiting_matches(WAITING_LISTED + 2)), user=user))

    [(question, _)] = user.questions
    assert question.count("OBS is not running") == WAITING_LISTED
    assert "\n...and 2 more.\n\n" in question


def test_run_batch_asks_about_the_waiting_matches_after_cleaning_and_renders_them_first(log):
    matches = FakeMatches(match(MatchStatus.DOWNLOADED), match(MatchStatus.DOWNLOADED))
    matches.wait_for_user(1, "OBS is not running.")
    jobs = FakeJobs(matches)
    user = FakeUser(Answer.YES)
    run = fake_run(log, jobs, user=user)

    run_batch(1, run)

    assert jobs.calls[:3] == ["cleaner", "scraper", "renderer"]
    assert len(user.questions) == 1
    assert matches.rows[1].status == MatchStatus.EDITED
    assert matches.rows[2].status == MatchStatus.DOWNLOADED


NO_NEW_REPLAYS = "No new ranked-doubles pro replays in the last 3 days."


def test_run_batch_takes_the_new_matches_through_the_stages_without_a_notice(log):
    jobs = FakeJobs(FakeMatches(), scraper=[scrapes(match(MatchStatus.READY), last_line="Registered: 1 new replay.")])
    run = fake_run(log, jobs)

    run_batch(5, run)

    assert jobs.matches.statuses() == [MatchStatus.EDITED]
    assert run.notices == []


def test_run_batch_tells_when_the_scraper_added_nothing_and_still_finishes_what_earlier_runs_left(log):
    jobs = FakeJobs(FakeMatches(match(MatchStatus.RENDERED)), scraper=[exits(0, NO_NEW_REPLAYS)])
    run = fake_run(log, jobs)

    run_batch(5, run)

    assert jobs.calls == ["cleaner", "scraper", "editor", "metadata", "uploader", "uploader", "cleaner"]
    assert run.notices == [f"The scraper added no matches: {NO_NEW_REPLAYS}"]


def test_run_batch_ends_after_the_scraper_when_it_added_nothing_and_nothing_waits_for_a_stage(log, caplog):
    matches = FakeMatches(match(MatchStatus.CLEANED), match(MatchStatus.FAILED), match(MatchStatus.DOWNLOADED))
    matches.wait_for_user(3, "OBS is not running.")
    jobs = FakeJobs(matches, scraper=[exits(0, NO_NEW_REPLAYS)])
    run = fake_run(log, jobs, user=FakeUser(Answer.NO))

    run_batch(5, run)

    assert jobs.calls == ["cleaner", "scraper"]
    assert run.results == []
    assert run.notices == [f"The scraper added no matches: {NO_NEW_REPLAYS}"]
    assert caplog.messages[-1] == "Nothing waits for any stage."


QUOTA = "YouTube API error: 403 quotaExceeded: Quota exceeded."


def test_run_batch_skips_the_uploads_but_still_cleans_when_youtube_takes_no_more_from_the_start(log, caplog):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True, thumbnail_set=True), match(MatchStatus.RENDERED))
    jobs = FakeJobs(matches, uploader=[exits(JobExit.YOUTUBE_LIMIT, QUOTA)])
    run = fake_run(log, jobs)

    run_batch(5, run)

    assert jobs.calls == ["uploader", "cleaner", "scraper", "editor", "metadata", "cleaner"]
    assert matches.rows[2].status == MatchStatus.EDITED and matches.rows[2].titled
    assert run.uploads_paused == QUOTA
    assert run.results[-1].stage is UPLOAD and run.results[-1].done == 0
    assert "Skipping the uploads: they are paused for this run." in caplog.messages


def test_run_batch_skips_the_last_youtube_check_but_still_cleans_when_youtube_takes_no_more_uploads(log):
    matches = FakeMatches(match(MatchStatus.EDITED, titled=True))
    jobs = FakeJobs(matches, uploader=[exits(JobExit.YOUTUBE_LIMIT, QUOTA)])
    run = fake_run(log, jobs)

    run_batch(5, run)

    assert jobs.calls == ["cleaner", "scraper", "uploader", "cleaner"]
    assert run.uploads_paused == QUOTA


def test_run_stopped_logs_why_and_tells_it_first(log, caplog):
    run = fake_run(log, FakeJobs(FakeMatches()))
    run.notices.append(f"The scraper added no matches: {NO_NEW_REPLAYS}")

    assert run_stopped(run, "downloader failed with a temporary error 4 times in a row: timed out") is False

    assert caplog.messages == ["Run stopped: downloader failed with a temporary error 4 times in a row: timed out"]
    assert run.notices == [
        "The run stopped: downloader failed with a temporary error 4 times in a row: timed out",
        f"The scraper added no matches: {NO_NEW_REPLAYS}",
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
