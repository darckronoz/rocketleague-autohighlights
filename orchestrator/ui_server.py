"""The orchestrator's page, served on this PC only: where the run is, how many matches wait for each stage, every setting
of settings.toml to edit, and a button that starts a run.

Runs with the orchestrator's Windows Python, as a run does. A run it starts is run_pipeline.py with that same Python,
in the background: it keeps going when this server stops.
"""

import argparse
import os
import subprocess
import sys
import threading
from http import HTTPStatus
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
import uvicorn
from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from autohighlights_common.jobs import use_published_db
from autohighlights_common.matches import MatchRepository, MatchStatus

from popups import NO_WINDOW
from run_pipeline import RUN_LOCK, STAGES, run_settings
from settings import (
    ENV_FILE,
    EXAMPLE_FILE,
    SETTINGS_FILE,
    Settings,
    SettingsChanged,
    SettingsError,
    editable_settings,
    logs_folder,
    read_settings_file,
    save_settings,
)
from stages import OpenMatches
from status import RunStatus, read_status, status_file

ORCHESTRATOR_DIR = Path(__file__).resolve().parent
PAGE_DIR = ORCHESTRATOR_DIR / "ui"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
# Starts the run in a process group of its own, so Ctrl+C in this server's console doesn't reach it. The flag only
# exists on Windows: elsewhere, where the tests also run, no flag is needed.
NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

RunState = Literal["idle", "starting", "running"]


class RunLauncher:
    """Starts runs of the pipeline in the background, and tells whether the last one it started still runs.

    Each run gets a hidden console of its own: its jobs open no window that would take the focus from Rocket League,
    and closing this server's console doesn't stop it. Its pop-ups still show, as each is a process of its own. It runs
    with `environ`, the environment this server started with, so it reads the .env file as it is when the run starts.
    """

    def __init__(self, environ: Mapping[str, str], python: str = sys.executable, folder: Path = ORCHESTRATOR_DIR):
        self.environ = dict(environ)
        self.python = python
        self.folder = folder
        self._process: subprocess.Popen | None = None

    def start(self, videos: int) -> None:
        """Start a run that puts `videos` videos on YouTube. Raises OSError if it can't start."""
        self._process = subprocess.Popen(
            [self.python, "run_pipeline.py", "--videos", str(videos)],
            cwd=self.folder,
            env=self.environ,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW | NEW_PROCESS_GROUP,
        )

    def running(self) -> int | None:
        """The process ID of the last run it started, while that run goes on."""
        if self._process is None or self._process.poll() is not None:
            return None
        return self._process.pid


class StageCount(BaseModel):
    job: str
    waiting: int


class MatchCounts(BaseModel):
    """How many matches wait for each stage's job, in the order of the pipeline, and how many are past the stages."""

    stages: list[StageCount]
    # On YouTube with their thumbnail, waiting for YouTube to process them.
    processing: int
    waiting_for_user: int
    failed: int
    uploaded: int
    cleaned: int


class StatusAnswer(BaseModel):
    """`running` while a run, check or job holds the run lock, then `run` says what it does, if it said. `starting`
    while the run this server started has yet to take it, checking the settings, Docker and the DB."""

    state: RunState
    run: RunStatus | None = None
    matches: MatchCounts | None = None
    db_error: str | None = None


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


def match_counts(matches: MatchRepository) -> MatchCounts:
    """The counts of the orchestrator's own queues, so a match counts where a run would take it."""
    by_status = matches.count_by_status()
    return MatchCounts(
        stages=[StageCount(job=stage.step.name, waiting=stage.queue.count(matches)) for stage in STAGES],
        processing=len(matches.processing_uploads()),
        waiting_for_user=by_status[MatchStatus.WAITING_FOR_USER],
        failed=by_status[MatchStatus.FAILED],
        uploaded=by_status[MatchStatus.UPLOADED],
        cleaned=by_status[MatchStatus.CLEANED],
    )


def problems(error: SettingsError) -> dict[str, list[str]]:
    return {"problems": list(error.problems)}


def create_app(open_matches: OpenMatches, launcher: RunLauncher, settings_file: Path = SETTINGS_FILE,
               example_file: Path = EXAMPLE_FILE, env_file: Path = ENV_FILE,
               page_dir: Path = PAGE_DIR) -> FastAPI:
    """The page's server, which reads the DB with `open_matches` and starts runs with `launcher`."""
    app = FastAPI(title="AutoHighlights orchestrator", docs_url=None, redoc_url=None, openapi_url=None)
    # Only this PC's own names: a page elsewhere can't reach the server through a name of its own that points here.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])
    # A start, from the check that nothing runs to the launch, so two clicks can't start two runs.
    starting = threading.Lock()

    def run_status_file() -> Path | None:
        try:
            return status_file(logs_folder(read_settings_file(settings_file)))
        except SettingsError:
            return None

    def current_status() -> StatusAnswer:
        own_run = launcher.running()
        try:
            with open_matches() as matches:
                lock_held: bool | None = matches.lock_held(RUN_LOCK)
                counts, db_error = match_counts(matches), None
        except psycopg.Error as error:
            lock_held, counts, db_error = None, None, f"Could not read the DB: {str(error).strip()}"
        path = run_status_file()
        run = read_status(path) if path else None
        if lock_held is None and run is not None and run.pid == own_run:
            # The DB can't say who holds the lock, but this server's own run says it holds it.
            lock_held = True
        if lock_held:
            state: RunState = "running"
        else:
            state, run = ("starting" if own_run else "idle"), None
        return StatusAnswer(state=state, run=run, matches=counts, db_error=db_error)

    @app.get("/api/status")
    def get_status() -> StatusAnswer:
        return current_status()

    @app.post("/api/runs", status_code=HTTPStatus.ACCEPTED)
    def start_run(start: StartRun) -> StatusAnswer:
        with starting:
            if current_status().state != "idle":
                raise HTTPException(HTTPStatus.CONFLICT,
                                    "A run, check or job is in progress. Start a run once it ends.")
            try:
                run_settings(read_settings_file(settings_file), str(start.videos), tuple(dotenv_values(env_file)))
            except SettingsError as error:
                raise HTTPException(HTTPStatus.UNPROCESSABLE_CONTENT, problems(error)) from None
            try:
                launcher.start(start.videos)
            except OSError as error:
                raise HTTPException(HTTPStatus.INTERNAL_SERVER_ERROR,
                                    f"Could not start the run: {error}") from None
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
    print(f"The orchestrator's page: {url}\nCtrl+C stops the page. A run it started goes on.", flush=True)
    serve(create_app(MatchRepository.from_env, launcher), host=HOST, port=arguments.port, access_log=False,
          log_level="warning")


if __name__ == "__main__":
    main()
