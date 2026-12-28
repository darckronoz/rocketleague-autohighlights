"""The pipeline's settings: settings.toml at the repo root, which a run checks as a whole before it starts, then
passes to the jobs. The orchestrator is their only source: the jobs have no defaults of their own."""

import hashlib
import os
import threading
import tomllib
from collections.abc import Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Self

import tomlkit
from pydantic import Field, ValidationError, model_validator
from tomlkit.exceptions import InvalidStringError, ParseError
from tomlkit.items import AbstractTable, Array, Item, String

from autohighlights_common.settings import (
    JOB_SETTINGS,
    ChannelSettings,
    EditorSettings,
    MetadataSettings,
    PositiveInt,
    RendererSettings,
    ScraperSettings,
    Section,
    ShortsSettings,
    TopSettings,
    UploaderSettings,
    error_details,
    utf16_length,
    words_in,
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
JOB_FOLDERS = ("replays", "renders", "edits", "thumbnails", "assets", "shorts")
# The longest value Windows allows in one environment variable, in UTF-16 code units.
MAX_VARIABLE_LENGTH = 32_767
# Held while settings.toml is saved, so two saves at once can't each miss the other's change.
SAVING = threading.Lock()

Folder = Annotated[str, Field(min_length=1)]


class SettingsError(Exception):
    """settings.toml can't be read, or one of its settings is invalid. Each of `problems` says what is wrong."""

    def __init__(self, *problems: str):
        super().__init__(" ".join(problems))
        self.problems = problems


class SettingsChanged(Exception):
    """settings.toml changed since its settings were read to be edited, such as by hand: saving them would undo that
    change."""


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
    shorts: Folder

    def path(self, name: str) -> Path:
        return folder_path(getattr(self, name))

    @model_validator(mode="after")
    def shorts_apart(self) -> Self:
        """The ready shorts stay until you delete them: no job may delete files in their folder, nor make shorts in the
        folders the cleaner empties."""
        shorts = self.path("shorts")
        conflicts = []
        for name in type(self).model_fields:
            if name == "shorts":
                continue
            other = self.path(name)
            if shorts == other:
                conflicts.append(f"shorts ({shorts}) must not be the same folder as {name}")
            elif shorts.is_relative_to(other):
                conflicts.append(f"shorts ({shorts}) must not be inside {name} ({other})")
            elif other.is_relative_to(shorts):
                conflicts.append(f"shorts ({shorts}) must not be around {name} ({other})")
        if conflicts:
            raise ValueError("; ".join(conflicts))
        return self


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
    top: TopSettings
    shorts: ShortsSettings

    @model_validator(mode="after")
    def headers_are_true(self) -> Self:
        """The intro's header of each playlist has no word its kind of match bans, nor llm.banned_words."""
        problems = []
        for playlist, header in self.editor.texts.headers.items():
            kind = self.metadata.kinds[playlist]
            if banned := words_in(header, [*kind.banned_words, *self.metadata.llm.banned_words]):
                problems.append(f"editor.texts' header of {playlist} matches has words that are banned for them: "
                                f"{', '.join(banned)}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def top_texts_fit(self) -> Self:
        """The title and the description of a top of `top.goals` goals fit YouTube's limits, whatever the names."""
        if problems := self.metadata.top.problems(self.top.goals):
            raise ValueError(f"metadata.top: {'; '.join(problems)}")
        return self


def folder_path(folder: str) -> Path:
    """A folder of the settings: absolute, or relative to the repo root."""
    return (REPO_DIR / folder).resolve()


def read_settings_file(path: Path = SETTINGS_FILE) -> dict[str, Any]:
    """The settings file as TOML, not checked yet. Raises SettingsError if it can't be read."""
    return _parse(path, _read(path))


def editable_settings(path: Path = SETTINGS_FILE, example: Path = EXAMPLE_FILE) -> tuple[dict[str, Any], str]:
    """The settings file as TOML, not checked yet, to edit, and its version, which `save_settings` needs. Without the
    file, the example's settings, and the version "", so saving creates it. Raises SettingsError if it can't be
    read."""
    if not path.exists():
        return read_settings_file(example), ""
    content = _read(path)
    return _parse(path, content), _version(content)


def settings_version(path: Path = SETTINGS_FILE) -> str:
    """A fingerprint of the settings file as it is now, or "" if there is none. Raises SettingsError if it can't be
    read."""
    return _version(_read(path)) if path.exists() else ""


def save_settings(values: Mapping[str, Any], version: str, path: Path = SETTINGS_FILE,
                  example: Path = EXAMPLE_FILE) -> str:
    """Check `values`, every setting, and write them to the settings file, which had `version` when they were read
    from it. Only the settings that changed are rewritten, so its comments and layout stay. Without the file, it is
    created from the example, with its comments. Returns the file's new version.

    Raises SettingsError with every problem found in `values`, or if the file can't be read or written, and
    SettingsChanged if the file changed since `version`."""
    settings = check_settings(values)
    with SAVING:
        if settings_version(path) != version:
            raise SettingsChanged(f"{path.name} changed since you loaded it, such as by hand. Reload it, then make "
                                  "your change again.")
        source = path if path.exists() else example
        current = _read(source)
        read = _parse(source, current)
        try:
            document = tomlkit.parse(current.decode("utf-8"))
        except ParseError as error:
            raise SettingsError(f"{source.name} is not valid TOML: {error}.") from None
        _sync(document, settings.model_dump(), read)
        content = document.as_string().encode("utf-8")
        if check_settings(_parse(path, content)) != settings:
            raise RuntimeError(f"The settings written to {path.name} would not read back as saved.")
        _write(path, content)
    return _version(content)


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise SettingsError(f"{path.name} not found in {path.parent}. Copy {EXAMPLE_FILE.name} to {path.name} "
                            "there, then change what you need.") from None
    except OSError as error:
        raise SettingsError(f"Could not read {path}: {error}") from None


def _parse(path: Path, content: bytes) -> dict[str, Any]:
    try:
        return tomllib.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SettingsError(f"{path.name} is not valid TOML: {error}.") from None


def _version(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _write(path: Path, content: bytes) -> None:
    """Replace the file with `content` at once, so a run that starts meanwhile reads either the old or the new."""
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        temporary.write_bytes(content)
        os.replace(temporary, path)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise SettingsError(f"Could not write {path}: {error}") from None


def _sync(table: AbstractTable | tomlkit.TOMLDocument, values: Mapping[str, Any], read: Mapping[str, Any]) -> None:
    """Make `table` hold `values`, a table of settings, changing only what differs from `read`, the table as a run reads
    it: a key not in `values` is removed, a missing one is added, and a changed value replaced in the style of the one
    it replaces."""
    for key in [key for key in table if key not in values]:
        del table[key]
    for key, value in values.items():
        old = table.item(key) if key in table else None
        if isinstance(value, dict):
            if not isinstance(old, AbstractTable):
                table[key] = old = tomlkit.table()
            _sync(old, value, read[key] if isinstance(read.get(key), dict) else {})
        elif key not in read or not _same(read[key], value):
            table[key] = _styled(old, value)


def _same(old: Any, new: Any) -> bool:
    """Whether two values are the same setting, type included: 1 is not 1.0, and true is not 1."""
    if type(old) is not type(new):
        return False
    if isinstance(old, list):
        return len(old) == len(new) and all(_same(a, b) for a, b in zip(old, new))
    return old == new


def _styled(old: Item | None, value: Any) -> Item:
    """`value` as a TOML item in the style of `old`, the item it replaces: a literal string, which keeps backslashes as
    they are, stays literal if it can, and a list written one item per line stays so. A string with a line break is
    written over several lines."""
    if isinstance(value, str):
        multiline = "\n" in value
        if isinstance(old, String) and old.type.is_literal():
            try:
                return tomlkit.string(value, literal=True, multiline=multiline)
            except InvalidStringError:
                pass
        return tomlkit.string(value, multiline=multiline)
    if isinstance(value, list):
        array = tomlkit.array()
        array.extend(value)
        return array.multiline(isinstance(old, Array) and "\n" in old.as_string())
    return tomlkit.item(value)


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
        missing_sections = {name for name in Settings.model_fields if name not in raw}
        raise SettingsError(*(
            f"[{where}] is missing from {SETTINGS_FILE.name}. Copy the whole section from {EXAMPLE_FILE.name}."
            if where in missing_sections else f"{where or 'the file'} in {SETTINGS_FILE.name}: {message}."
            for where, message in error_details(error, MESSAGES)
        )) from None
    if too_long := [variable_too_long(name, value) for name, value in job_variables(settings).items()
                    if utf16_length(value) > MAX_VARIABLE_LENGTH]:
        raise SettingsError(*too_long)
    return settings


def job_environment(settings: Settings) -> dict[str, str]:
    """What the jobs read from the orchestrator's environment: each job's settings as JSON, the folders they use as
    absolute paths, and the model Ollama downloads."""
    folders = {f"{name.upper()}_HOST_DIR": str(settings.folders.path(name)) for name in JOB_FOLDERS}
    return folders | job_variables(settings) | {"LLM_MODEL": settings.metadata.llm.model}


def job_variables(settings: Settings) -> dict[str, str]:
    """Each job's settings, as the JSON of the sections it reads, by the variable the job reads them from."""
    sections = {name: getattr(settings, name) for name in Settings.model_fields}
    return {
        model.ENV: model.model_validate({name: sections[name] for name in model.model_fields}).model_dump_json()
        for model in JOB_SETTINGS
    }


def variable_too_long(name: str, value: str) -> str:
    job = name.removesuffix("_SETTINGS").lower()
    return (f"{job} in {SETTINGS_FILE.name}: its settings are {utf16_length(value):,} characters long as JSON, more "
            f"than the {MAX_VARIABLE_LENGTH:,} Windows can pass to the job. Shorten its longest texts.")
