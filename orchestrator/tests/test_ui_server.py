import os
import subprocess
import sys
import time
from datetime import datetime
from http import HTTPStatus

import psycopg
import pytest
from fastapi.testclient import TestClient

from autohighlights_common.matches import MatchStatus

from fakes import EXAMPLE_SETTINGS, FakeMatches, match
from popups import NO_WINDOW
from settings import EXAMPLE_FILE, Settings, read_settings_file, settings_version
from status import RunStatus, status_file
from ui_server import NEW_PROCESS_GROUP, RunLauncher, create_app, parse_arguments

OWN_PID = 4242


class FakeLauncher:
    """A fake `RunLauncher`: `pid` is the run it started that still goes on, if any."""

    def __init__(self, pid: int | None = None, error: OSError | None = None):
        self.pid = pid
        self.error = error
        self.started: list[int] = []

    def start(self, videos: int) -> None:
        if self.error:
            raise self.error
        self.started.append(videos)
        self.pid = OWN_PID

    def running(self) -> int | None:
        return self.pid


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


def client(files, matches=None, launcher=None) -> TestClient:
    app = create_app(matches if matches is not None else FakeMatches(), launcher or FakeLauncher(),
                     settings_file=files / "settings.toml", example_file=EXAMPLE_FILE, env_file=files / ".env",
                     page_dir=files / "page")
    return TestClient(app, base_url="http://127.0.0.1")


def write_status(files, pid: int = OWN_PID) -> None:
    """The status a run with the process ID `pid` keeps in the logs folder."""
    run = RunStatus(pid=pid, mode="run", started_at=datetime(2026, 12, 9, 9, 0).astimezone(), videos=5,
                    videos_made=2, batch=1, step="Rendering match 1 of 3: x")
    status_file(files / "logs").write_text(run.model_dump_json(), encoding="utf-8")


def test_status_counts_the_matches_waiting_for_each_stage_and_past_them(files):
    matches = FakeMatches(
        match(MatchStatus.READY), match(MatchStatus.READY), match(MatchStatus.DOWNLOADED),
        match(MatchStatus.RENDERED), match(MatchStatus.EDITED), match(MatchStatus.EDITED, titled=True),
        match(MatchStatus.EDITED, titled=True, thumbnail_set=True), match(MatchStatus.UPLOADED),
        match(MatchStatus.CLEANED), match(MatchStatus.CLEANED), match(MatchStatus.FAILED),
        match(MatchStatus.WAITING_FOR_USER),
    )

    answer = client(files, matches).get("/api/status")

    assert answer.status_code == HTTPStatus.OK
    assert answer.json() == {
        "state": "idle",
        "run": None,
        "matches": {
            "stages": [{"job": "downloader", "waiting": 2}, {"job": "renderer", "waiting": 1},
                       {"job": "editor", "waiting": 1}, {"job": "metadata", "waiting": 1},
                       {"job": "uploader", "waiting": 1}],
            "processing": 1, "waiting_for_user": 1, "failed": 1, "uploaded": 1, "cleaned": 2,
        },
        "db_error": None,
    }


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
    answer = client(files, launcher=FakeLauncher(pid=OWN_PID)).get("/api/status").json()

    assert (answer["state"], answer["run"]) == ("starting", None)


def test_status_without_the_db_trusts_only_the_status_of_its_own_run(files):
    write_status(files)

    own = client(files, db_down, FakeLauncher(pid=OWN_PID)).get("/api/status").json()
    other = client(files, db_down, FakeLauncher(pid=7)).get("/api/status").json()
    none = client(files, db_down).get("/api/status").json()

    assert (own["state"], own["run"]["pid"]) == ("running", OWN_PID)
    assert (other["state"], other["run"]) == ("starting", None)
    assert (none["state"], none["run"], none["matches"]) == ("idle", None, None)
    assert none["db_error"] == "Could not read the DB: connection refused"


def test_start_runs_the_pipeline_for_the_videos_asked_for(files):
    launcher = FakeLauncher()

    answer = client(files, launcher=launcher).post("/api/runs", json={"videos": 3})

    assert answer.status_code == HTTPStatus.ACCEPTED
    assert answer.json()["state"] == "starting"
    assert launcher.started == [3]


@pytest.mark.parametrize(("matches", "launcher"), [(FakeMatches(locked=True), FakeLauncher()),
                                                   (FakeMatches(), FakeLauncher(pid=OWN_PID))])
def test_start_refuses_while_a_run_is_in_progress(files, matches, launcher):
    answer = client(files, matches, launcher).post("/api/runs", json={"videos": 3})

    assert answer.status_code == HTTPStatus.CONFLICT
    assert answer.json() == {"detail": "A run, check or job is in progress. Start a run once it ends."}
    assert launcher.started == []


def test_start_refuses_what_a_run_would_refuse(files):
    settings = files / "settings.toml"
    settings.write_text(settings.read_text(encoding="utf-8").replace("crf = 20", "crf = 60"), encoding="utf-8")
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


def test_run_launcher_runs_the_pipeline_with_the_environment_it_was_given(tmp_path):
    (tmp_path / "run_pipeline.py").write_text(
        "import os, sys, time\n"
        "time.sleep(0.5)\n"
        "open('ran.txt', 'w').write(' '.join(sys.argv[1:]) + ' ' + os.environ['MARK'])\n",
        encoding="utf-8")
    launcher = RunLauncher({**os.environ, "MARK": "given"}, folder=tmp_path)

    assert launcher.running() is None
    launcher.start(4)
    assert launcher.running() is not None

    deadline = time.monotonic() + 10
    while launcher.running() is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert launcher.running() is None
    assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "--videos 4 given"


def test_parse_arguments_takes_the_port():
    assert parse_arguments([]).port == 8765
    assert parse_arguments(["--port", "9000"]).port == 9000


@pytest.mark.skipif(sys.platform != "win32", reason="the flags only exist on Windows")
def test_run_launcher_starts_the_run_without_a_window_in_a_process_group_of_its_own():
    assert NO_WINDOW == subprocess.CREATE_NO_WINDOW
    assert NEW_PROCESS_GROUP == subprocess.CREATE_NEW_PROCESS_GROUP
