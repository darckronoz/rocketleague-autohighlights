"""The orchestrator's page, served on this PC only: where the run is, how many matches and videos wait for each stage, every
setting of settings.toml to edit, a button that starts a run, and one that checks that everything is ready, with the
result of the checks for as long as the server runs.

Runs with the orchestrator's Windows Python, as a run does. A run or check it starts is run_pipeline.py with that same
Python, in the background: it keeps going when this server stops.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

import psycopg
import uvicorn
from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from autohighlights_common.highlights import HighlightRepository, ShortStage, SkipReason
from autohighlights_common.jobs import use_published_db
from autohighlights_common.matches import Eligibility
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import ScraperSettings, TopSettings
from autohighlights_common.tops import TopRepository, TopStep
from autohighlights_common.videos import VideoStatus

from popups import NO_WINDOW
from run_pipeline import RUN_LOCK, STAGES, run_settings
from settings import (
    ENV_FILE,
    EXAMPLE_FILE,
    SETTINGS_FILE,
    FolderSettings,
    Settings,
    SettingsChanged,
    SettingsError,
    editable_settings,
    logs_folder,
    read_settings_file,
    save_settings,
)
from stages import OpenMatches, OpenShorts, OpenTops
from status import RunResult, RunStatus, now, read_result, read_status, status_file

ORCHESTRATOR_DIR = Path(__file__).resolve().parent
PAGE_DIR = ORCHESTRATOR_DIR / "ui"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
# The most packages of shorts the page lists.
PACKAGES_LISTED = 20
# Starts the run in a process group of its own, so Ctrl+C in this server's console doesn't reach it. The flag only
# exists on Windows: elsewhere, where the tests also run, no flag is needed.
NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

RunState = Literal["idle", "starting", "running"]
# What the page starts: a run, or a check that everything is ready (--check).
Launch = Literal["run", "check"]
CheckState = Literal["unchecked", "checking", "ready", "attention"]


@dataclass(frozen=True)
class Launched:
    """A run or check the page started, which goes on, and its process ID."""

    launch: Launch
    pid: int


@dataclass(frozen=True)
class Started:
    """A run or check the launcher started: its process, and the file it writes its result to."""

    launch: Launch
    process: subprocess.Popen
    result: Path


@dataclass(frozen=True)
class Ended:
    """How a run or check the page started ended: its exit code, and its result, unless it ended without one."""

    launch: Launch
    exit_code: int
    result: RunResult | None


class RunLauncher:
    """Starts runs and checks of the pipeline in the background, tells whether the last one it started still runs, and
    how it ended, from the result it wrote with --result in `results`.

    Each gets a hidden console of its own: its jobs open no window that would take the focus from Rocket League, and
    closing this server's console doesn't stop it. Its pop-ups still show, as each is a process of its own. It runs with
    `environ`, the environment this server started with, so it reads the .env file as it is when it starts.
    """

    def __init__(self, environ: Mapping[str, str], python: str = sys.executable, folder: Path = ORCHESTRATOR_DIR,
                 results: Path = Path(tempfile.gettempdir())):
        self.environ = dict(environ)
        self.python = python
        self.folder = folder
        self.results = results
        # The last run or check it started, until `ended` says how it ended.
        self._started: Started | None = None

    def start_run(self, videos: int) -> None:
        """Start a run that puts `videos` videos on YouTube. Raises OSError if it can't start."""
        self._start("run", "--videos", str(videos))

    def start_check(self) -> None:
        """Start a check that everything is ready to run. Raises OSError if it can't start."""
        self._start("check", "--check")

    def running(self) -> Launched | None:
        """The last run or check it started, while it goes on."""
        started = self._started
        if started is None or started.process.poll() is not None:
            return None
        return Launched(started.launch, started.process.pid)

    def ended(self) -> Ended | None:
        """How the last run or check it started ended, once it ended. Only the first call after it ended says so."""
        started = self._started
        if started is None or started.process.poll() is None:
            return None
        self._started = None
        ended = Ended(started.launch, started.process.returncode, read_result(started.result))
        try:
            started.result.unlink(missing_ok=True)
        except OSError:
            pass  # A file left in the temporary folder harms nothing.
        return ended

    def _start(self, launch: Launch, *arguments: str) -> None:
        result = self.results / f"autohighlights-result-{uuid4().hex}.json"
        process = subprocess.Popen(
            [self.python, "run_pipeline.py", *arguments, "--result", str(result)],
            cwd=self.folder,
            env=self.environ,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW | NEW_PROCESS_GROUP,
        )
        self._started = Started(launch, process, result)


class CheckIndicator(BaseModel):
    """Whether everything was ready, for as long as this server runs, from the checks and runs started from the page.
    `unchecked` until a check ended, and `checking` while one goes on. `ready` once a check passed. `attention` once a
    check failed, or, once a check passed, a run stopped or failed a match or a video: then `problems` says what, and `cause`
    whether a check or a run found it. `checked_at` is when the last check ended."""

    state: CheckState = "unchecked"
    checked_at: datetime | None = None
    cause: Launch | None = None
    problems: list[str] = []


def after(indicator: CheckIndicator, ended: Ended, ended_at: datetime) -> CheckIndicator:
    """The indicator once a run or check started from the page ended as `ended` says, at `ended_at`."""
    result = ended.result
    if ended.launch == "check":
        if ended.exit_code == 0:
            return CheckIndicator(state="ready", checked_at=ended_at)
        problems = result.notices if result and result.notices else [without_result(ended)]
        return CheckIndicator(state="attention", checked_at=ended_at, cause="check", problems=problems)
    if indicator.state == "unchecked":
        return indicator
    problems = []
    if ended.exit_code != 0:
        # Once a run stopped, its first notice says why.
        problems.append(result.notices[0] if result and result.notices else without_result(ended))
    if result:
        problems.extend(result.failed)
    if not problems:
        return indicator
    return CheckIndicator(state="attention", checked_at=indicator.checked_at, cause="run", problems=problems)


def without_result(ended: Ended) -> str:
    return f"The {ended.launch} ended with exit code {ended.exit_code} and left no result. Its log may say why."


class StageCount(BaseModel):
    job: str
    waiting: int


class Counts(BaseModel):
    """How many matches or videos wait for each stage's job, in the order of the pipeline, and how many of them wait
    for no stage."""

    stages: list[StageCount]
    # The videos on YouTube with their thumbnail, waiting for YouTube to process them.
    processing: int
    uploaded: int
    cleaned: int
    # The videos waiting for the user.
    waiting_for_user: int
    # The videos that lost a match, waiting for the scraper to find another.
    incomplete: int
    failed_videos: int
    failed_matches: int
    # The replays saved until their player has enough for a whole video, as the scraper's settings say which. None
    # while they have a problem.
    unused_replays: int | None


class Package(BaseModel):
    """A short with a package, on YouTube or not: its title, and the folder on this PC with its video and its
    text for each platform."""

    title: str
    folder: str


class Shorts(BaseModel):
    """How many shorts are in each state, apart from the videos (see ShortCounts), and the last ones packaged,
    newest first, without those whose folder is gone, such as once you posted them and deleted it. `packages` is None while
    the settings' folders have a problem."""

    pending: int
    blocked: int
    rendered: int
    ready: int
    processing: int
    uploaded: int
    skipped: dict[SkipReason, int]
    failed: dict[ShortStage, int]
    packages: list[Package] | None


class TopInProgress(BaseModel):
    """The top to work on, and what it needs next: `goals` when it waits for more of them."""

    number: int
    needs: TopStep | Literal["goals"]


class Tops(BaseModel):
    """The "Top 20 goals" videos: whether the runs make them, how many goals wait for the next one and how many it takes,
    the one in progress or due, and how many YouTube is processing, has, or could not process. `enabled` and
    `goals_needed` are None while the settings of the tops have a problem."""

    enabled: bool | None
    goals_waiting: int
    goals_needed: int | None
    in_progress: TopInProgress | None
    processing: int
    uploaded: int
    failed: int


class StatusAnswer(BaseModel):
    """`running` while a run, check or job holds the run lock, then `run` says what it does, if it said. `starting`
    while the run or check this server started has yet to take it, checking the settings, Docker and the DB. `check`
    is the check indicator."""

    state: RunState
    run: RunStatus | None = None
    counts: Counts | None = None
    shorts: Shorts | None = None
    tops: Tops | None = None
    db_error: str | None = None
    check: CheckIndicator


class StartRun(BaseModel):
    videos: Annotated[int, Field(ge=1)]


class SettingsForm(BaseModel):
    """The settings to edit, the JSON schema of every setting, and the version that saving them needs. `exists` is
    false until settings.toml exists: then the settings are the example's, and saving creates it."""

    values: dict[str, Any]
    json_schema: dict[str, Any]
    version: str
    exists: bool


class SaveSettings(BaseModel):
    values: dict[str, Any]
    version: str


class Saved(BaseModel):
    version: str


def read_counts(matches: MatchRepository, eligibility: Eligibility | None) -> Counts:
    """The counts of the orchestrator's own queues, so each match and video counts where a run would take it. The
    replays saved for later count only with `eligibility`, which says which the scraper may use."""
    videos = matches.count_videos_by_status()
    return Counts(
        stages=[StageCount(job=stage.step.name, waiting=stage.queue.count(matches)) for stage in STAGES],
        processing=len(matches.processing_uploads()),
        uploaded=videos[VideoStatus.UPLOADED],
        cleaned=videos[VideoStatus.CLEANED],
        waiting_for_user=videos[VideoStatus.WAITING_FOR_USER],
        incomplete=videos[VideoStatus.INCOMPLETE],
        failed_videos=videos[VideoStatus.FAILED],
        failed_matches=matches.count_failed_matches(),
        unused_replays=None if eligibility is None else matches.count_unused_replays(eligibility),
    )


def read_shorts(shorts: HighlightRepository, folder: Path | None) -> Shorts:
    """The counts of the shorts, and the last packages in `folder`, folders.shorts, unless it's
    unknown."""
    packages = None
    if folder is not None:
        packaged = [(short.title, folder / short.package_path) for short in shorts.packaged_shorts(PACKAGES_LISTED)]
        packages = [Package(title=title, folder=str(path)) for title, path in packaged if path.is_dir()]
    return Shorts(**asdict(shorts.short_counts()), packages=packages)


def read_tops(tops: TopRepository, settings: TopSettings | None) -> Tops:
    counts, unfinished = tops.top_counts(), tops.unfinished_top()
    progress = tops.progress(settings.goals_to_pick_from) if settings else None
    in_progress = None
    if progress:
        in_progress = TopInProgress(number=progress.number, needs=progress.step)
    elif settings and unfinished:
        in_progress = TopInProgress(number=unfinished.number, needs="goals")
    return Tops(
        enabled=settings.enabled if settings else None,
        goals_waiting=counts.usable_goals,
        goals_needed=settings.goals_to_pick_from if settings else None,
        in_progress=in_progress,
        processing=counts.processing,
        uploaded=counts.uploaded,
        failed=counts.failed,
    )


def problems(error: SettingsError) -> dict[str, list[str]]:
    return {"problems": list(error.problems)}


def create_app(open_matches: OpenMatches, open_shorts: OpenShorts, open_tops: OpenTops, launcher: RunLauncher,
               settings_file: Path = SETTINGS_FILE, example_file: Path = EXAMPLE_FILE, env_file: Path = ENV_FILE,
               page_dir: Path = PAGE_DIR, clock: Callable[[], datetime] = now) -> FastAPI:
    """The page's server, which reads the DB with `open_matches`, `open_shorts` and `open_tops`, and starts runs and checks with
    `launcher`."""
    app = FastAPI(title="AutoHighlights orchestrator", docs_url=None, redoc_url=None, openapi_url=None)
    # Only this PC's own names: a page elsewhere can't reach the server through a name of its own that points here.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])
    # Held while the launcher and the indicator are read or changed: a start holds it from the look at what runs to the
    # launch, so two clicks can't start two runs.
    guard = threading.RLock()
    # Changes only while `guard` is held.
    indicator = CheckIndicator()

    def run_status_file() -> Path | None:
        try:
            return status_file(logs_folder(read_settings_file(settings_file)))
        except SettingsError:
            return None

    def scraper_eligibility() -> Eligibility | None:
        """Which replays the scraper may use, or None while its settings have a problem."""
        try:
            return ScraperSettings.model_validate(read_settings_file(settings_file).get("scraper")).eligibility
        except (SettingsError, ValidationError):
            return None

    def shorts_folder() -> Path | None:
        """folders.shorts, or None while [folders] has a problem."""
        try:
            return FolderSettings.model_validate(read_settings_file(settings_file).get("folders")).path("shorts")
        except (SettingsError, ValidationError):
            return None

    def top_settings() -> TopSettings | None:
        """The settings of the tops, or None while they have a problem."""
        try:
            return TopSettings.model_validate(read_settings_file(settings_file).get("top"))
        except (SettingsError, ValidationError):
            return None

    def current_status() -> StatusAnswer:
        nonlocal indicator
        with guard:
            if ended := launcher.ended():
                indicator = after(indicator, ended, clock())
            own = launcher.running()
            check = CheckIndicator(state="checking") if own and own.launch == "check" else indicator
        try:
            with open_matches() as matches:
                lock_held: bool | None = matches.lock_held(RUN_LOCK)
                counts = read_counts(matches, scraper_eligibility())
            with open_shorts() as opened:
                shorts = read_shorts(opened, shorts_folder())
            with open_tops() as opened_tops:
                tops, db_error = read_tops(opened_tops, top_settings()), None
        except psycopg.Error as error:
            lock_held = counts = shorts = tops = None
            db_error = f"Could not read the DB: {str(error).strip()}"
        path = run_status_file()
        run = read_status(path) if path else None
        if lock_held is None and run is not None and own and run.pid == own.pid:
            # The DB can't say who holds the lock, but this server's own run says it holds it.
            lock_held = True
        if lock_held:
            state: RunState = "running"
        else:
            state, run = ("starting" if own else "idle"), None
        return StatusAnswer(state=state, run=run, counts=counts, shorts=shorts, tops=tops, db_error=db_error,
                            check=check)

    def refuse_while_busy(what: str) -> None:
        """Raises HTTPException with 409 unless nothing is in progress. Call it holding `guard`."""
        if current_status().state != "idle":
            raise HTTPException(HTTPStatus.CONFLICT, f"A run, check or job is in progress. Start {what} once it ends.")

    def launch(what: str, start: Callable[[], None]) -> None:
        """Start the run or check with `start`. Raises HTTPException with 500 if it can't start."""
        try:
            start()
        except OSError as error:
            raise HTTPException(HTTPStatus.INTERNAL_SERVER_ERROR, f"Could not start the {what}: {error}") from None

    @app.get("/api/status")
    def get_status() -> StatusAnswer:
        return current_status()

    @app.post("/api/runs", status_code=HTTPStatus.ACCEPTED)
    def start_run(start: StartRun) -> StatusAnswer:
        with guard:
            refuse_while_busy("a run")
            try:
                run_settings(read_settings_file(settings_file), str(start.videos), tuple(dotenv_values(env_file)))
            except SettingsError as error:
                raise HTTPException(HTTPStatus.UNPROCESSABLE_CONTENT, problems(error)) from None
            launch("run", lambda: launcher.start_run(start.videos))
        return current_status()

    @app.post("/api/checks", status_code=HTTPStatus.ACCEPTED)
    def start_check() -> StatusAnswer:
        with guard:
            refuse_while_busy("a check")
            launch("check", launcher.start_check)
        return current_status()

    @app.get("/api/settings")
    def get_settings() -> SettingsForm:
        try:
            values, version = editable_settings(settings_file, example_file)
        except SettingsError as error:
            raise HTTPException(HTTPStatus.CONFLICT, f"{error} Fix it by hand, then reload.") from None
        return SettingsForm(values=values, json_schema=Settings.model_json_schema(), version=version,
                            exists=bool(version))

    @app.put("/api/settings")
    def put_settings(save: SaveSettings) -> Saved:
        try:
            return Saved(version=save_settings(save.values, save.version, settings_file, example_file))
        except SettingsChanged as error:
            raise HTTPException(HTTPStatus.CONFLICT, str(error)) from None
        except SettingsError as error:
            raise HTTPException(HTTPStatus.UNPROCESSABLE_CONTENT, problems(error)) from None

    app.mount("/", StaticFiles(directory=page_dir, html=True), name="page")
    return app


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve the orchestrator's page on this PC.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"the port to serve it on, at {HOST} (default: {DEFAULT_PORT})")
    return parser.parse_args(argv)


def main(serve: Callable[..., None] = uvicorn.run) -> None:
    arguments = parse_arguments()
    # Before .env is loaded: a run reads .env itself, and a value loaded here would win over the file's.
    launcher = RunLauncher(os.environ)
    load_dotenv(ENV_FILE)
    use_published_db()
    # Exits now, saying which, if a DB setting is missing from .env, rather than at the first look at the DB.
    MatchRepository.from_env()
    url = f"http://{HOST}:{arguments.port}"
    print(f"The orchestrator's page: {url}\nCtrl+C stops the page. A run or check it started goes on.", flush=True)
    app = create_app(MatchRepository.from_env, HighlightRepository.from_env, TopRepository.from_env, launcher)
    serve(app, host=HOST, port=arguments.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
