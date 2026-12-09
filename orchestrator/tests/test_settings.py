import copy

import pytest

from autohighlights_common.settings import JOB_SETTINGS

from fakes import EXAMPLE_SETTINGS, SETTINGS
from settings import (
    MAX_VARIABLE_LENGTH,
    Settings,
    SettingsError,
    check_settings,
    folder_path,
    job_environment,
    logs_folder,
    moved_keys,
    read_settings_file,
)
from steps import REPO_DIR


def test_the_example_lists_every_setting_with_a_valid_default():
    assert set(EXAMPLE_SETTINGS) == set(Settings.model_fields)
    assert check_settings(EXAMPLE_SETTINGS) == SETTINGS


def test_read_settings_file_says_to_copy_the_example_when_there_is_none(tmp_path):
    with pytest.raises(SettingsError) as error:
        read_settings_file(tmp_path / "settings.toml")

    assert str(error.value) == (f"settings.toml not found in {tmp_path}. Copy settings.example.toml to settings.toml "
                                "there, then change what you need.")


def test_read_settings_file_says_where_the_toml_is_wrong(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text("[run]\nvideo_count = \n", encoding="utf-8")

    with pytest.raises(SettingsError, match=r"^settings\.toml is not valid TOML: .*line 2"):
        read_settings_file(path)


def test_logs_folder_is_read_before_the_rest_is_checked():
    assert logs_folder({"folders": {"logs": "data/logs"}, "run": "not checked yet"}) == REPO_DIR / "data" / "logs"


@pytest.mark.parametrize("raw", [{}, {"folders": "logs"}, {"folders": {}}, {"folders": {"logs": ""}},
                                 {"folders": {"logs": 5}}])
def test_logs_folder_refuses_settings_without_a_folder_for_the_logs(raw):
    with pytest.raises(SettingsError, match=r"^folders\.logs in settings\.toml must be the folder for the logs"):
        logs_folder(raw)


def test_folders_are_relative_to_the_repo_root_unless_absolute(tmp_path):
    assert folder_path("data/renders") == REPO_DIR / "data" / "renders"
    assert folder_path(str(tmp_path)) == tmp_path


def test_check_settings_lists_every_missing_unknown_and_invalid_setting():
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    del raw["scraper"]["days_back"]
    raw["scraper"]["day_back"] = 7
    raw["renderer"]["fps"] = "60"
    del raw["channel"]
    raw["extra"] = {}

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    assert error.value.problems == (
        "channel in settings.toml: missing. Copy it from settings.example.toml.",
        "scraper.days_back in settings.toml: missing. Copy it from settings.example.toml.",
        "scraper.day_back in settings.toml: unknown setting. Remove it, or check its name in settings.example.toml.",
        "renderer.fps in settings.toml: Input should be a valid integer.",
        "extra in settings.toml: unknown setting. Remove it, or check its name in settings.example.toml.",
    )


def test_check_settings_refuses_settings_too_long_to_pass_to_a_job():
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["metadata"]["title_phrases"] = [f"{{name}} {index:04d}" + " jugando" * 9 for index in range(500)]

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    [problem] = error.value.problems
    assert problem.startswith("metadata in settings.toml: its settings are ")
    assert problem.endswith(f"characters long as JSON, more than the {MAX_VARIABLE_LENGTH:,} Windows can pass to the "
                            "job. Shorten its longest texts.")


def test_job_environment_passes_the_folders_as_absolute_paths():
    environment = job_environment(SETTINGS)

    assert {name: environment[name] for name in environment if name.endswith("_HOST_DIR")} == {
        f"{name}_HOST_DIR": str(REPO_DIR / "data" / name.lower())
        for name in ("REPLAYS", "RENDERS", "EDITS", "THUMBNAILS", "ASSETS")
    }


def test_job_environment_passes_each_job_the_sections_it_reads(monkeypatch):
    environment = job_environment(SETTINGS)

    for model in JOB_SETTINGS:
        monkeypatch.setenv(model.ENV, environment[model.ENV])
        read = model.from_env()
        assert {name: getattr(read, name) for name in model.model_fields} == {
            name: getattr(SETTINGS, name) for name in model.model_fields}


def test_the_run_settings_give_the_waits_as_durations():
    assert [wait.total_seconds() for wait in SETTINGS.run.retry_waits] == [30, 60, 120]
    assert SETTINGS.run.answer_timeout.total_seconds() == 300


def test_moved_keys_says_where_each_key_settings_toml_replaced_went():
    keys = ["BALLCHASING_API_TOKEN", "RENDERS_HOST_DIR", "POSTGRES_HOST_PORT", "UPLOAD_SLOTS", "SCRAPE_COUNT"]

    assert moved_keys(keys) == [
        "RENDERS_HOST_DIR in .env is no longer read: set folders.renders in settings.toml instead. "
        "Remove it from .env.",
        "UPLOAD_SLOTS in .env is no longer read: set uploader.slots in settings.toml instead. Remove it from .env.",
        "SCRAPE_COUNT in .env is no longer read: the orchestrator asks the scraper for what each batch needs, or "
        "--count with --job scraper. Remove it from .env.",
    ]


@pytest.mark.parametrize("key", ["VIDEO_COUNT", "BATCH_SIZE", "REPLAYS_HOST_DIR", "EDITS_HOST_DIR",
                                 "THUMBNAILS_HOST_DIR", "ASSETS_HOST_DIR", "LOGS_HOST_DIR", "UPLOAD_TIMEZONE",
                                 "UPLOAD_MIN_LEAD_MINUTES"])
def test_moved_keys_names_a_setting_that_exists_for_each_moved_key(key):
    [problem] = moved_keys([key])
    section, name = problem.split(" set ")[1].split(" in settings.toml")[0].split(".")

    assert name in EXAMPLE_SETTINGS[section]
