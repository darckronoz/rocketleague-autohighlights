"""The pipeline's settings: settings.toml at the repo root, which a run checks as a whole before it starts, then
passes to the jobs. The orchestrator is their only source: the jobs have no defaults of their own."""

import tomllib
from collections.abc import Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError

from autohighlights_common.settings import (
    JOB_SETTINGS,
    ChannelSettings,
    EditorSettings,
    MetadataSettings,
    PositiveInt,
    RendererSettings,
    ScraperSettings,
    Section,
    UploaderSettings,
    error_details,
)

from steps import REPO_DIR

SETTINGS_FILE = REPO_DIR / "settings.toml"
EXAMPLE_FILE = REPO_DIR / "settings.example.toml"
# Secrets and the DB connection. The orchestrator loads it into the environment it runs the jobs with.
ENV_FILE = REPO_DIR / ".env"
# What a problem with a setting says, in place of pydantic's message, for the problems most likely in a file edited by
# hand.
MESSAGES = {
    "missing": f"missing. Copy it from {EXAMPLE_FILE.name}",
    "extra_forbidden": f"unknown setting. Remove it, or check its name in {EXAMPLE_FILE.name}",
}
# The folders the jobs use, which the orchestrator passes as <NAME>_HOST_DIR: Docker Compose mounts them in the jobs'
# containers, and the renderer reads them.
JOB_FOLDERS = ("replays", "renders", "edits", "thumbnails", "assets")
# The longest value Windows allows in one environment variable, in UTF-16 code units.
MAX_VARIABLE_LENGTH = 32_767

Folder = Annotated[str, Field(min_length=1)]


class SettingsError(Exception):
    """settings.toml can't be read, or one of its settings is invalid. Each of `problems` says what is wrong."""

    def __init__(self, *problems: str):
        super().__init__(" ".join(problems))
        self.problems = problems


class RunSettings(Section):
    video_count: PositiveInt
    batch_size: PositiveInt
    retry_waits_seconds: list[PositiveInt]
    render_failures_in_a_row: PositiveInt
    render_failures_in_run: PositiveInt
    answer_timeout_minutes: PositiveInt

    @property
    def retry_waits(self) -> tuple[timedelta, ...]:
        return tuple(timedelta(seconds=seconds) for seconds in self.retry_waits_seconds)

    @property
    def answer_timeout(self) -> timedelta:
        return timedelta(minutes=self.answer_timeout_minutes)


class FolderSettings(Section):
    """Absolute, or relative to the repo root."""

    replays: Folder
    renders: Folder
    edits: Folder
    thumbnails: Folder
    assets: Folder
    logs: Folder

    def path(self, name: str) -> Path:
        return folder_path(getattr(self, name))


# Keys the .env file held before settings.toml, and what replaced each one. A run refuses them, so an old value is
# never ignored without a word.
MOVED_KEYS = {
    "VIDEO_COUNT": "set run.video_count in settings.toml instead",
    "BATCH_SIZE": "set run.batch_size in settings.toml instead",
    "SCRAPE_COUNT": "the orchestrator asks the scraper for what each batch needs, or --count with --job scraper",
    **{
        f"{name.upper()}_HOST_DIR": f"set folders.{name} in settings.toml instead"
        for name in FolderSettings.model_fields
    },
    "UPLOAD_TIMEZONE": "set uploader.timezone in settings.toml instead",
    "UPLOAD_SLOTS": "set uploader.slots in settings.toml instead",
    "UPLOAD_MIN_LEAD_MINUTES": "set uploader.min_lead_minutes in settings.toml instead",
}


def moved_keys(dotenv_keys: Iterable[str]) -> list[str]:
    """A problem for each of `dotenv_keys`, the keys of the .env file, that settings.toml replaced."""
    return [f"{key} in .env is no longer read: {MOVED_KEYS[key]}. Remove it from .env."
            for key in dotenv_keys if key in MOVED_KEYS]


class Settings(Section):
    run: RunSettings
    folders: FolderSettings
    channel: ChannelSettings
    scraper: ScraperSettings
    renderer: RendererSettings
    editor: EditorSettings
    metadata: MetadataSettings
    uploader: UploaderSettings


def folder_path(folder: str) -> Path:
    """A folder of the settings: absolute, or relative to the repo root."""
    return (REPO_DIR / folder).resolve()


def read_settings_file(path: Path = SETTINGS_FILE) -> dict[str, Any]:
    """The settings file as TOML, not checked yet. Raises SettingsError if it can't be read."""
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except FileNotFoundError:
        raise SettingsError(f"{path.name} not found in {path.parent}. Copy {EXAMPLE_FILE.name} to {path.name} "
                            "there, then change what you need.") from None
    except tomllib.TOMLDecodeError as error:
        raise SettingsError(f"{path.name} is not valid TOML: {error}.") from None
    except OSError as error:
        raise SettingsError(f"Could not read {path}: {error}") from None


def logs_folder(raw: Mapping[str, Any]) -> Path:
    """The logs folder of the settings as read, which the run needs before it checks the rest, to log what it finds.
    Raises SettingsError if it is missing or not a folder."""
    folders = raw.get("folders")
    logs = folders.get("logs") if isinstance(folders, dict) else None
    if not isinstance(logs, str) or not logs:
        raise SettingsError(f"folders.logs in {SETTINGS_FILE.name} must be the folder for the logs, such as "
                            "\"data/logs\".")
    return folder_path(logs)


def check_settings(raw: Mapping[str, Any]) -> Settings:
    """The settings as read, checked. Raises SettingsError with every problem found: each missing, unknown or invalid
    setting, and each job whose settings are too long to pass it."""
    try:
        settings = Settings.model_validate(raw)
    except ValidationError as error:
        raise SettingsError(*(f"{where or 'the file'} in {SETTINGS_FILE.name}: {message}."
                              for where, message in error_details(error, MESSAGES))) from None
    if too_long := [variable_too_long(name, value) for name, value in job_variables(settings).items()
                    if utf16_length(value) > MAX_VARIABLE_LENGTH]:
        raise SettingsError(*too_long)
    return settings


def job_environment(settings: Settings) -> dict[str, str]:
    """What the jobs read from the orchestrator's environment: each job's settings as JSON, and the folders they use as
    absolute paths."""
    folders = {f"{name.upper()}_HOST_DIR": str(settings.folders.path(name)) for name in JOB_FOLDERS}
    return folders | job_variables(settings)


def job_variables(settings: Settings) -> dict[str, str]:
    """Each job's settings, as the JSON of the sections it reads, by the variable the job reads them from."""
    sections = {name: getattr(settings, name) for name in Settings.model_fields}
    return {
        model.ENV: model.model_validate({name: sections[name] for name in model.model_fields}).model_dump_json()
        for model in JOB_SETTINGS
    }


def utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def variable_too_long(name: str, value: str) -> str:
    job = name.removesuffix("_SETTINGS").lower()
    return (f"{job} in {SETTINGS_FILE.name}: its settings are {utf16_length(value):,} characters long as JSON, more "
            f"than the {MAX_VARIABLE_LENGTH:,} Windows can pass to the job. Shorten its longest texts.")
