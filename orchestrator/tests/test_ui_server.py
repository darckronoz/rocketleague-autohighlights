import os
import subprocess
import sys
import time
from datetime import datetime
from http import HTTPStatus

import psycopg
import pytest
from fastapi.testclient import TestClient

from autohighlights_common.highlights import PackagedShort, ShortCounts, ShortStage, SkipReason
from autohighlights_common.settings import ScraperSettings
from autohighlights_common.tops import TopStep
from autohighlights_common.videos import VideoStatus

from fakes import (
    DOWNLOADED,
    EXAMPLE_SETTINGS,
    READY,
    RENDERED,
    FakeMatches,
    FakeShorts,
    FakeTops,
    edited,
    uploaded_to_youtube,
    video,
)
from popups import NO_WINDOW
from settings import EXAMPLE_FILE, Settings, read_settings_file, settings_version
from status import RunResult, RunStatus, status_file
from ui_server import NEW_PROCESS_GROUP, Ended, Launched, RunLauncher, create_app, parse_arguments

OWN_PID = 4242
OWN_RUN = Launched("run", OWN_PID)
NOW = datetime(2026, 12, 9, 10, 52).astimezone()
UNCHECKED = {"state": "unchecked", "checked_at": None, "cause": None, "problems": []}


class FakeLauncher:
    """A fake `RunLauncher`: `current` is the run or check it started that goes on, if any, until `finish` ends it."""

    def __init__(self, current: Launched | None = None, error: OSError | None = None):
        self.current = current
        self.error = error
        # Each start, as "run <videos>" or "check".
        self.started: list[str] = []
        self._ended: Ended | None = None

    def start_run(self, videos: int) -> None:
        self._start("run", f"run {videos}")

    def start_check(self) -> None:
        self._start("check", "check")

    def running(self) -> Launched | None:
        return self.current

    def ended(self) -> Ended | None:
        ended, self._ended = self._ended, None
        return ended

    def finish(self, exit_code: int, result: RunResult | None = None) -> None:
        self._ended, self.current = Ended(self.current.launch, exit_code, result), None

    def _start(self, launch: str, call: str) -> None:
        if self.error:
            raise self.error
        self.started.append(call)
        self.current = Launched(launch, OWN_PID)


def db_down():
    raise psycopg.OperationalError("connection refused\n")


@pytest.fixture
def files(tmp_path):
    """settings.toml as the example, with the logs in `tmp_path`, an empty .env, and the page."""
    logs = tmp_path / "logs"
    logs.mkdir()
    settings = tmp_path / "settings.toml"
    settings.write_text(EXAMPLE_FILE.read_text(encoding="utf-8").replace('logs = "data/logs"', f"logs = '{logs}'"),
                        encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text("BALLCHASING_API_TOKEN=token\n", encoding="utf-8")
    page = tmp_path / "page"
    page.mkdir()
    (page / "index.html").write_text("<!DOCTYPE html><title>Orchestrator</title>", encoding="utf-8")
    return tmp_path


def client(files, matches=None, launcher=None, shorts=None, tops=None) -> TestClient:
    app = create_app(matches if matches is not None else FakeMatches(), shorts or FakeShorts(),
                     tops or FakeTops(), launcher or FakeLauncher(), settings_file=files / "settings.toml",
                     example_file=EXAMPLE_FILE, env_file=files / ".env",
                     page_dir=files / "page", clock=lambda: NOW)
    return TestClient(app, base_url="http://127.0.0.1")


def write_status(files, pid: int = OWN_PID) -> None:
    """The status a run with the process ID `pid` keeps in the logs folder."""
    run = RunStatus(pid=pid, mode="run", started_at=datetime(2026, 12, 9, 9, 0).astimezone(), videos=5,
                    videos_made=2, batch=1, step="Rendering match 1 of 3: x")
    status_file(files / "logs").write_text(run.model_dump_json(), encoding="utf-8")


def test_status_counts_what_waits_for_each_stage_and_what_waits_for_none(files):
    matches = FakeMatches(
        video(READY, READY, DOWNLOADED), video(RENDERED, RENDERED), edited(), edited(titled=True),
        uploaded_to_youtube(), video(RENDERED, status=VideoStatus.UPLOADED),
        video(RENDERED, status=VideoStatus.CLEANED), video(RENDERED, status=VideoStatus.CLEANED),
        video(RENDERED, status=VideoStatus.FAILED), video(DOWNLOADED, status=VideoStatus.WAITING_FOR_USER),
        video(READY, RENDERED),
    )
    matches.fail_match(len(matches.matches), "Render rejected.")

    answer = client(files, matches).get("/api/status")

    assert answer.status_code == HTTPStatus.OK
    assert answer.json() == {
        "state": "idle",
        "run": None,
        "counts": {
            "stages": [{"job": "downloader", "waiting": 2}, {"job": "renderer", "waiting": 1},
                       {"job": "editor", "waiting": 1}, {"job": "metadata", "waiting": 1},
                       {"job": "uploader", "waiting": 1}],
            "processing": 1, "uploaded": 1, "cleaned": 2, "waiting_for_user": 1, "incomplete": 1,
            "failed_videos": 1, "failed_matches": 1, "unused_replays": 7,
        },
        "shorts": {"pending": 0, "blocked": 0, "rendered": 0, "ready": 0, "processing": 0,
                   "uploaded": 0, "skipped": {}, "failed": {},
                   "packages": []},
        "tops": {"enabled": True, "goals_waiting": 0, "goals_needed": 80, "in_progress": None, "processing": 0,
                 "uploaded": 0, "failed": 0},
        "db_error": None,
        "check": UNCHECKED,
    }
    assert matches.eligibility == ScraperSettings.model_validate(EXAMPLE_SETTINGS["scraper"]).eligibility


def test_status_counts_the_shorts_and_lists_the_packages_whose_folder_is_still_there(files):
    settings = files / "settings.toml"
    settings.write_text(settings.read_text(encoding="utf-8").replace('shorts = "data/shorts"',
                                                                     f"shorts = '{files / 'shorts'}'"), encoding="utf-8")
    (files / "shorts" / "ready" / "s2").mkdir(parents=True)
    shorts = FakeShorts(
        counts=ShortCounts(1, 2, 3, 4, 7, 8, {SkipReason.UNDER_MIN_LENGTH: 5}, {ShortStage.RENDER: 6}),
        packaged=(PackagedShort("s3", "Posted and deleted", "ready/s3"), PackagedShort("s2", "Zen no perdona", "ready/s2")),
    )

    assert client(files, shorts=shorts).get("/api/status").json()["shorts"] == {
        "pending": 1, "blocked": 2, "rendered": 3, "ready": 4, "processing": 7, "uploaded": 8,
        "skipped": {"under_min_length": 5}, "failed": {"render": 6},
        "packages": [{"title": "Zen no perdona", "folder": str(files / "shorts" / "ready" / "s2")}],
    }


def test_status_still_counts_the_shorts_while_the_folders_settings_have_a_problem(files):
    settings = files / "settings.toml"
    settings.write_text(settings.read_text(encoding="utf-8").replace('shorts = "data/shorts"', 'shorts = "data/edits"'),
                        encoding="utf-8")

    answer = client(files, shorts=FakeShorts(counts=ShortCounts(ready=1))).get("/api/status").json()

    assert (answer["shorts"]["ready"], answer["shorts"]["packages"]) == (1, None)


def test_status_without_the_shorts_says_the_db_could_not_be_read(files):
    answer = client(files, shorts=db_down).get("/api/status").json()

    assert (answer["shorts"], answer["counts"]) == (None, None)
    assert "Could not read the DB" in answer["db_error"]


@pytest.mark.parametrize("change", [
    lambda text: text.replace('"Zen | steam:76561198144145654"', '"Zen steam:1"'),
    lambda text: text.replace("[scraper]", "[old_scraper]"),
], ids=["a wrong player", "no scraper section"])
def test_status_counts_no_saved_replays_while_the_scraper_s_settings_have_a_problem(files, change):
    settings = files / "settings.toml"
    settings.write_text(change(settings.read_text(encoding="utf-8")), encoding="utf-8")
    matches = FakeMatches(video(READY))

    counts = client(files, matches).get("/api/status").json()["counts"]

    assert (counts["unused_replays"], counts["stages"][0]) == (None, {"job": "downloader", "waiting": 1})
    assert matches.eligibility is None


def test_status_says_what_the_run_holding_the_lock_does(files):
    write_status(files, pid=999)

    answer = client(files, FakeMatches(locked=True)).get("/api/status").json()

    assert answer["state"] == "running"
    assert {key: answer["run"][key] for key in ("pid", "mode", "videos", "videos_made", "batch", "step")} == {
        "pid": 999, "mode": "run", "videos": 5, "videos_made": 2, "batch": 1, "step": "Rendering match 1 of 3: x"}


def test_status_says_a_run_holds_the_lock_even_without_its_status(files):
    answer = client(files, FakeMatches(locked=True)).get("/api/status").json()

    assert (answer["state"], answer["run"]) == ("running", None)


def test_status_ignores_the_file_a_killed_run_left(files):
    write_status(files)

    answer = client(files).get("/api/status").json()

    assert (answer["state"], answer["run"]) == ("idle", None)


def test_status_says_the_run_it_started_is_starting_until_it_holds_the_lock(files):
    answer = client(files, launcher=FakeLauncher(OWN_RUN)).get("/api/status").json()

    assert (answer["state"], answer["run"]) == ("starting", None)


def test_status_without_the_db_trusts_only_the_status_of_its_own_run(files):
    write_status(files)

    own = client(files, db_down, FakeLauncher(OWN_RUN)).get("/api/status").json()
    other = client(files, db_down, FakeLauncher(Launched("run", 7))).get("/api/status").json()
    none = client(files, db_down).get("/api/status").json()

    assert (own["state"], own["run"]["pid"]) == ("running", OWN_PID)
    assert (other["state"], other["run"]) == ("starting", None)
    assert (none["state"], none["run"], none["counts"]) == ("idle", None, None)
    assert none["db_error"] == "Could not read the DB: connection refused"


def test_start_runs_the_pipeline_for_the_videos_asked_for(files):
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/runs", json={"videos": 3})

    assert answer.status_code == HTTPStatus.ACCEPTED
    assert answer.json()["state"] == "starting"
    assert launcher.started == ["run 3"]


@pytest.mark.parametrize(("matches", "launcher"), [(FakeMatches(locked=True), FakeLauncher()),
                                                   (FakeMatches(), FakeLauncher(OWN_RUN))])
def test_start_refuses_while_a_run_is_in_progress(files, matches, launcher):
    answer = client(files, matches, launcher).post("/api/runs", json={"videos": 3})

    assert answer.status_code == HTTPStatus.CONFLICT
    assert answer.json() == {"detail": "A run, check or job is in progress. Start a run once it ends."}
    assert launcher.started == []


def test_start_refuses_what_a_run_would_refuse(files):
    settings = files / "settings.toml"
    # The first crf is [editor]'s.
    settings.write_text(settings.read_text(encoding="utf-8").replace("crf = 20", "crf = 60", 1), encoding="utf-8")
    (files / ".env").write_text("UPLOAD_SLOTS=12:00\n", encoding="utf-8")
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/runs", json={"videos": 3})

    assert answer.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert answer.json() == {"detail": {"problems": [
        "UPLOAD_SLOTS in .env is no longer read: set uploader.slots in settings.toml instead. Remove it from .env.",
        "editor.crf in settings.toml: Input should be less than or equal to 51.",
    ]}}
    assert launcher.started == []


def test_start_refuses_fewer_than_one_video(files):
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/runs", json={"videos": 0})

    assert answer.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert launcher.started == []


def test_start_says_when_the_run_cannot_start(files):
    answer = client(files, launcher=FakeLauncher(error=FileNotFoundError("no python.exe"))).post(
        "/api/runs", json={"videos": 1})

    assert answer.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert answer.json() == {"detail": "Could not start the run: no python.exe"}


def test_settings_gives_the_file_s_settings_their_schema_and_its_version(files):
    answer = client(files).get("/api/settings").json()

    assert answer["values"] == read_settings_file(files / "settings.toml")
    assert answer["json_schema"] == Settings.model_json_schema()
    assert answer["version"] == settings_version(files / "settings.toml")
    assert answer["exists"] is True


def test_settings_gives_the_example_s_until_the_file_exists(files):
    (files / "settings.toml").unlink()

    answer = client(files).get("/api/settings").json()

    assert (answer["values"], answer["version"], answer["exists"]) == (EXAMPLE_SETTINGS, "", False)


def test_settings_refuses_a_file_that_is_not_valid_toml(files):
    (files / "settings.toml").write_text("[run\n", encoding="utf-8")

    answer = client(files).get("/api/settings")

    assert answer.status_code == HTTPStatus.CONFLICT
    assert answer.json()["detail"].startswith("settings.toml is not valid TOML: ")
    assert answer.json()["detail"].endswith(" Fix it by hand, then reload.")


def test_saving_the_settings_writes_them_and_gives_the_new_version(files):
    page = client(files)
    form = page.get("/api/settings").json()
    form["values"]["editor"]["crf"] = 18

    answer = page.put("/api/settings", json={"values": form["values"], "version": form["version"]})

    assert answer.status_code == HTTPStatus.OK
    assert answer.json() == {"version": settings_version(files / "settings.toml")}
    assert read_settings_file(files / "settings.toml")["editor"]["crf"] == 18


def test_saving_the_settings_lists_every_problem(files):
    page = client(files)
    form = page.get("/api/settings").json()
    form["values"]["editor"]["crf"] = 60

    answer = page.put("/api/settings", json={"values": form["values"], "version": form["version"]})

    assert answer.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert answer.json() == {"detail": {"problems": [
        "editor.crf in settings.toml: Input should be less than or equal to 51."]}}


def test_saving_the_settings_refuses_to_undo_a_change_made_since_they_were_read(files):
    page = client(files)
    form = page.get("/api/settings").json()
    settings = files / "settings.toml"
    settings.write_text(settings.read_text(encoding="utf-8").replace("crf = 20", "crf = 22"), encoding="utf-8")

    answer = page.put("/api/settings", json=form)

    assert answer.status_code == HTTPStatus.CONFLICT
    assert answer.json()["detail"].startswith("settings.toml changed since you loaded it")


def test_the_page_is_served_at_the_root(files):
    answer = client(files).get("/")

    assert answer.status_code == HTTPStatus.OK
    assert "<title>Orchestrator</title>" in answer.text


def test_requests_for_another_host_name_are_refused(files):
    answer = client(files).get("/api/status", headers={"Host": "attacker.example:8765"})

    assert answer.status_code == HTTPStatus.BAD_REQUEST


def test_json_without_its_content_type_is_refused(files):
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/runs", content='{"videos": 3}',
                                                   headers={"Content-Type": "text/plain"})

    assert answer.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert launcher.started == []


FAKE_PIPELINE = """\
import os, sys, time
from pathlib import Path

arguments = sys.argv[1:]
result = Path(arguments[arguments.index("--result") + 1])
time.sleep(0.5)
Path("ran.txt").write_text(" ".join(arguments[:arguments.index("--result")]) + " " + os.environ["MARK"])
if "--check" in arguments:
    result.write_text('{"succeeded": false, "notices": ["The check stopped: 1 check failed."]}')
    sys.exit(1)
"""


def wait_for_the_end(launcher: RunLauncher) -> Ended:
    deadline = time.monotonic() + 10
    while (ended := launcher.ended()) is None:
        assert time.monotonic() < deadline, "it did not end"
        time.sleep(0.05)
    return ended


def test_run_launcher_runs_the_pipeline_with_the_environment_it_was_given(tmp_path):
    (tmp_path / "run_pipeline.py").write_text(FAKE_PIPELINE, encoding="utf-8")
    launcher = RunLauncher({**os.environ, "MARK": "given"}, folder=tmp_path, results=tmp_path)

    assert launcher.running() is None
    launcher.start_run(4)
    assert launcher.running().launch == "run"
    assert launcher.ended() is None

    assert wait_for_the_end(launcher) == Ended("run", 0, None)
    assert launcher.running() is None
    assert launcher.ended() is None
    assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "--videos 4 given"


def test_run_launcher_says_how_a_check_ended_from_its_result_then_removes_it(tmp_path):
    (tmp_path / "run_pipeline.py").write_text(FAKE_PIPELINE, encoding="utf-8")
    launcher = RunLauncher({**os.environ, "MARK": "given"}, folder=tmp_path, results=tmp_path)

    launcher.start_check()
    assert launcher.running().launch == "check"

    assert wait_for_the_end(launcher) == Ended(
        "check", 1, RunResult(succeeded=False, notices=["The check stopped: 1 check failed."]))
    assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "--check given"
    assert list(tmp_path.glob("autohighlights-result-*")) == []


def test_parse_arguments_takes_the_port():
    assert parse_arguments([]).port == 8765
    assert parse_arguments(["--port", "9000"]).port == 9000


@pytest.mark.skipif(sys.platform != "win32", reason="the flags only exist on Windows")
def test_run_launcher_starts_the_run_without_a_window_in_a_process_group_of_its_own():
    assert NO_WINDOW == subprocess.CREATE_NO_WINDOW
    assert NEW_PROCESS_GROUP == subprocess.CREATE_NEW_PROCESS_GROUP

CHECK_FAILED = RunResult(succeeded=False, notices=[
    "The check stopped: 1 check failed. Fix what it says, then try again.",
    "Not ready: renderer exited with code 79: Cannot connect to OBS on port 4455. Is OBS open?"])
DOCKER_DOWN = RunResult(succeeded=False, notices=[
    "The run stopped: Docker is not running. Start Docker Desktop, then try again.",
    "Video 7 (tom) waits for you: OBS is not running. The next run asks you about it."])
FAILED_MATCH = "Failed in the renderer: 0b7d: Render rejected: corrupted."


def checked(page: TestClient, launcher: FakeLauncher, exit_code: int = 0, result: RunResult | None = None) -> dict:
    """The indicator once a check from the page ended with `exit_code` and `result`."""
    assert page.post("/api/checks").status_code == HTTPStatus.ACCEPTED
    launcher.finish(exit_code, result)
    return page.get("/api/status").json()["check"]


def ran(page: TestClient, launcher: FakeLauncher, exit_code: int = 0, result: RunResult | None = None) -> dict:
    """The indicator once a run from the page ended with `exit_code` and `result`."""
    assert page.post("/api/runs", json={"videos": 1}).status_code == HTTPStatus.ACCEPTED
    launcher.finish(exit_code, result)
    return page.get("/api/status").json()["check"]


def test_check_starts_a_check_and_the_indicator_says_it_is_checking(files):
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/checks")

    assert answer.status_code == HTTPStatus.ACCEPTED
    assert launcher.started == ["check"]
    assert (answer.json()["state"], answer.json()["check"]["state"]) == ("starting", "checking")


@pytest.mark.parametrize(("matches", "launcher"), [(FakeMatches(locked=True), FakeLauncher()),
                                                   (FakeMatches(), FakeLauncher(OWN_RUN))])
def test_check_refuses_while_a_run_is_in_progress(files, matches, launcher):
    answer = client(files, matches, launcher).post("/api/checks")

    assert answer.status_code == HTTPStatus.CONFLICT
    assert answer.json() == {"detail": "A run, check or job is in progress. Start a check once it ends."}
    assert launcher.started == []


def test_check_says_when_it_cannot_start(files):
    answer = client(files, launcher=FakeLauncher(error=FileNotFoundError("no python.exe"))).post("/api/checks")

    assert answer.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert answer.json() == {"detail": "Could not start the check: no python.exe"}


def test_the_indicator_is_ready_once_a_check_passes(files):
    launcher = FakeLauncher()

    check = checked(client(files, launcher=launcher), launcher, 0, RunResult(succeeded=True))

    assert check == {"state": "ready", "checked_at": NOW.isoformat(), "cause": None, "problems": []}


def test_the_indicator_lists_each_problem_a_failed_check_found(files):
    launcher = FakeLauncher()

    check = checked(client(files, launcher=launcher), launcher, 1, CHECK_FAILED)

    assert check == {"state": "attention", "checked_at": NOW.isoformat(), "cause": "check",
                     "problems": CHECK_FAILED.notices}


def test_the_indicator_says_a_check_failed_without_a_result(files):
    launcher = FakeLauncher()

    check = checked(client(files, launcher=launcher), launcher, 1)

    assert check["problems"] == ["The check ended with exit code 1 and left no result. Its log may say why."]


def test_once_ready_a_run_that_stops_turns_the_indicator_to_attention_with_why(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher)

    check = ran(page, launcher, 1, DOCKER_DOWN)

    assert check == {"state": "attention", "checked_at": NOW.isoformat(), "cause": "run",
                     "problems": ["The run stopped: Docker is not running. Start Docker Desktop, then try again."]}


def test_once_ready_a_run_that_failed_a_match_turns_the_indicator_to_attention(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher)

    check = ran(page, launcher, 0, RunResult(succeeded=True, failed=[FAILED_MATCH]))

    assert (check["state"], check["cause"], check["problems"]) == ("attention", "run", [FAILED_MATCH])


def test_once_ready_a_run_that_stops_without_a_result_says_its_exit_code(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher)

    check = ran(page, launcher, 1)

    assert check["problems"] == ["The run ended with exit code 1 and left no result. Its log may say why."]


def test_once_ready_a_run_that_goes_well_leaves_the_indicator_ready(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher)

    check = ran(page, launcher, 0, RunResult(succeeded=True, notices=["Uploads paused: quota."]))

    assert check["state"] == "ready"


def test_before_any_check_a_run_that_fails_leaves_the_indicator_unchecked(files):
    launcher = FakeLauncher()
    stopped = RunResult(succeeded=False, notices=["The run stopped: Docker is not running."], failed=[FAILED_MATCH])

    check = ran(client(files, launcher=launcher), launcher, 1, stopped)

    assert check == UNCHECKED


def test_while_checking_again_the_indicator_drops_what_the_last_check_found(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher, 1, CHECK_FAILED)

    page.post("/api/checks")

    assert page.get("/api/status").json()["check"] == {**UNCHECKED, "state": "checking"}


def test_a_check_that_passes_after_a_failure_makes_the_indicator_ready_again(files):
    launcher = FakeLauncher()
    page = client(files, launcher=launcher)
    checked(page, launcher, 1, CHECK_FAILED)

    assert checked(page, launcher)["state"] == "ready"


@pytest.mark.parametrize(("needs", "in_progress"), [
    (TopStep.EDIT, {"number": 1, "needs": "edit"}), (None, None),
])
def test_status_says_how_far_the_top_is_and_how_many_goals_wait_for_the_next_one(files, needs, in_progress):
    tops = FakeTops(needs, goals=18, processing=(3,))
    tops.uploaded = 2

    answer = client(files, tops=tops).get("/api/status").json()["tops"]

    assert answer == {"enabled": True, "goals_waiting": 18, "goals_needed": 80, "in_progress": in_progress,
                      "processing": 1, "uploaded": 2, "failed": 0}


def test_status_says_a_top_waits_for_goals(files):
    tops = FakeTops(TopStep.RECORD)
    tops.progress = lambda goals_to_pick_from: None

    assert client(files, tops=tops).get("/api/status").json()["tops"]["in_progress"] == {"number": 1, "needs": "goals"}


def test_status_counts_the_goals_while_the_settings_of_the_tops_have_a_problem(files):
    path = files / "settings.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("goals_to_pick_from = 80", "goals_to_pick_from = 1"),
                    encoding="utf-8")

    answer = client(files, tops=FakeTops(goals=18)).get("/api/status").json()["tops"]

    assert (answer["enabled"], answer["goals_waiting"], answer["goals_needed"]) == (None, 18, None)
