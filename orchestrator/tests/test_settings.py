import copy
import json
import shutil
from collections import Counter

import pytest

from autohighlights_common.settings import JOB_SETTINGS

from fakes import EXAMPLE_SETTINGS, SETTINGS
from settings import (
    EXAMPLE_FILE,
    MAX_VARIABLE_LENGTH,
    Settings,
    SettingsChanged,
    SettingsError,
    check_settings,
    editable_settings,
    folder_path,
    job_environment,
    logs_folder,
    moved_keys,
    read_settings_file,
    save_settings,
    settings_version,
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
        "[channel] is missing from settings.toml. Copy the whole section from settings.example.toml.",
        "scraper.days_back in settings.toml: missing. Copy it from settings.example.toml.",
        "scraper.day_back in settings.toml: unknown setting. Remove it, or check its name in settings.example.toml.",
        "renderer.fps in settings.toml: Input should be a valid integer.",
        "extra in settings.toml: unknown setting. Remove it, or check its name in settings.example.toml.",
    )


def test_a_settings_file_without_the_shorts_says_what_to_add_and_stays_as_it_is(tmp_path):
    path = tmp_path / "settings.toml"
    example = EXAMPLE_FILE.read_text(encoding="utf-8")
    without_shorts = example[:example.index("\n# The vertical shorts")].replace('shorts = "data/shorts"\n', "")
    path.write_text(without_shorts, encoding="utf-8")

    with pytest.raises(SettingsError) as error:
        check_settings(read_settings_file(path))

    assert error.value.problems == (
        "folders.shorts in settings.toml: missing. Copy it from settings.example.toml.",
        "[shorts] is missing from settings.toml. Copy the whole section from settings.example.toml.",
    )
    assert path.read_text(encoding="utf-8") == without_shorts


@pytest.mark.parametrize("shorts, problem", [
    ("data/renders", "shorts ({renders}) must not be the same folder as renders"),
    ("data/renders/../renders", "shorts ({renders}) must not be the same folder as renders"),
    ("data/renders/shorts", "shorts ({renders_shorts}) must not be inside renders ({renders})"),
    ("data/logs/shorts", "shorts ({logs_shorts}) must not be inside logs ({logs})"),
])
def test_the_shorts_folder_must_be_apart_from_the_other_folders(shorts, problem):
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["folders"]["shorts"] = shorts

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    data = REPO_DIR / "data"
    paths = {"renders": data / "renders", "renders_shorts": data / "renders" / "shorts", "logs": data / "logs",
             "logs_shorts": data / "logs" / "shorts"}
    assert error.value.problems == (f"folders in settings.toml: {problem.format(**paths)}.",)


def test_the_shorts_folder_must_not_hold_another_folder(tmp_path):
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["folders"] |= {"shorts": str(tmp_path), "edits": str(tmp_path / "edits"),
                       "thumbnails": str(tmp_path / "a" / "thumbnails")}

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    assert error.value.problems == (
        f"folders in settings.toml: shorts ({tmp_path}) must not be around edits ({tmp_path / 'edits'}); "
        f"shorts ({tmp_path}) must not be around thumbnails ({tmp_path / 'a' / 'thumbnails'}).",)


def test_the_shorts_folder_may_be_anywhere_else(tmp_path):
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["folders"]["shorts"] = str(tmp_path / "shorts")

    assert check_settings(raw).folders.path("shorts") == tmp_path / "shorts"


@pytest.mark.parametrize("header, text, problem", [
    ("private_header", "RANKED {size}V{size}", "header of private matches has words that are banned for them: ranked"),
    ("private_header", "COMPETITIVO {size}V{size}",
     "header of private matches has words that are banned for them: competitivo"),
    ("ranked_header", "GRAN FINAL", "header of ranked-doubles matches has words that are banned for them: final"),
])
def test_the_intro_header_of_a_playlist_says_nothing_its_kind_bans(header, text, problem):
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["editor"]["texts"][header] = text

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    assert error.value.problems == (f"the file in settings.toml: editor.texts' {problem}.",)


def test_check_settings_refuses_settings_too_long_to_pass_to_a_job():
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    # Told apart by letters: a title has no number of its own.
    raw["metadata"]["titles"]["hooks"] = [
        "{name} " + "".join(chr(ord("a") + int(digit)) for digit in f"{index:04d}") + " jugando" * 9
        for index in range(500)
    ]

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
        for name in ("REPLAYS", "RENDERS", "EDITS", "THUMBNAILS", "ASSETS", "SHORTS")
    }


def test_job_environment_passes_the_model_ollama_downloads():
    assert job_environment(SETTINGS)["LLM_MODEL"] == SETTINGS.metadata.llm.model


def test_job_environment_passes_each_job_the_sections_it_reads(monkeypatch):
    environment = job_environment(SETTINGS)

    for model in JOB_SETTINGS:
        monkeypatch.setenv(model.ENV, environment[model.ENV])
        read = model.from_env()
        assert {name: getattr(read, name) for name in model.model_fields} == {
            name: getattr(SETTINGS, name) for name in model.model_fields}


def test_job_environment_passes_the_shorts_settings_to_the_editor():
    editor = json.loads(job_environment(SETTINGS)["EDITOR_SETTINGS"])

    assert editor["shorts"] == SETTINGS.shorts.model_dump()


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


@pytest.fixture
def settings_file(tmp_path):
    path = tmp_path / "settings.toml"
    shutil.copy(EXAMPLE_FILE, path)
    return path


def changed(**sections) -> dict:
    """The example's settings, checked, with the settings in `sections` changed."""
    values = SETTINGS.model_dump()
    for section, settings in sections.items():
        values[section].update(settings)
    return values


def test_editable_settings_reads_the_file_and_its_version(settings_file):
    values, version = editable_settings(settings_file)

    assert values == EXAMPLE_SETTINGS
    assert version == settings_version(settings_file) != ""


def test_editable_settings_gives_the_example_s_until_the_file_exists(tmp_path):
    assert editable_settings(tmp_path / "settings.toml") == (EXAMPLE_SETTINGS, "")


def test_editable_settings_refuses_a_file_that_is_not_valid_toml(settings_file):
    settings_file.write_text("[run\n", encoding="utf-8")

    with pytest.raises(SettingsError, match=r"^settings\.toml is not valid TOML: "):
        editable_settings(settings_file)


def test_saving_the_settings_as_they_are_leaves_the_file_as_it_is(settings_file):
    content = settings_file.read_bytes()
    values, version = editable_settings(settings_file)

    assert save_settings(values, version, settings_file) == version
    assert settings_file.read_bytes() == content


def test_saving_rewrites_only_the_settings_that_changed_and_keeps_every_comment(settings_file):
    before = settings_file.read_text(encoding="utf-8").splitlines()
    titles = SETTINGS.metadata.titles.model_dump()
    titles["hooks"] = [*titles["hooks"], "{name} en otra dimensión"]
    values = changed(editor={"crf": 18}, metadata={"titles": titles, "learning": "Uno.\n\nDos."})

    version = save_settings(values, settings_version(settings_file), settings_file)

    after = settings_file.read_text(encoding="utf-8")
    assert version == settings_version(settings_file)
    assert check_settings(read_settings_file(settings_file)).model_dump() == values
    assert [line for line in before if line.startswith("#")] == [
        line for line in after.splitlines() if line.startswith("#")]
    assert "crf = 18\n" in after
    assert '    "Copia esto de {name} y sube de nivel",\n    "{name} en otra dimensión",\n]' in after
    assert 'learning = """Uno.\n\nDos."""' in after
    # Lines that appear more than once, such as [shorts]' crf = 20, count once each.
    assert list((Counter(before) - Counter(after.splitlines())).elements()) == [
        "crf = 20",
        'learning = """Si quieres aprender a jugar como un PRO, mira cómo {name} se posiciona, rota y decide cada '
        'jugada en {mode}.',
        "Síguenos y no te pierdas ningún video: hoy es {name}, mañana puedes ser tú 🔔\"\"\""]


def test_saving_writes_the_scraper_s_lists_of_players_and_playlists(settings_file):
    """As the page sends them: one per line of each list, and since as text."""
    players = ["Zen | steam:76561198144145654", "Vatira | steam:76561198960239428"]
    values = changed(scraper={"players": players, "playlists": ["private", "ranked-doubles"], "since": "2026-02-01"})

    save_settings(values, settings_version(settings_file), settings_file)

    after = settings_file.read_text(encoding="utf-8")
    assert check_settings(read_settings_file(settings_file)).model_dump() == values
    assert ('players = [\n    "Zen | steam:76561198144145654",\n    "Vatira | steam:76561198960239428",\n]\n'
            in after)
    assert 'playlists = ["private", "ranked-doubles"]\n' in after
    assert 'since = "2026-02-01"\n' in after


def test_a_settings_file_with_the_old_playlist_says_what_to_change():
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["scraper"]["playlist"] = raw["scraper"].pop("playlists")[0]

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    assert error.value.problems == (
        "scraper.playlists in settings.toml: missing. Copy it from settings.example.toml.",
        "scraper.playlist in settings.toml: unknown setting. Remove it, or check its name in settings.example.toml.",
    )


def test_saving_writes_a_float_setting_as_a_float(settings_file):
    save_settings(changed(editor={"min_demolished_seconds": 2}), settings_version(settings_file), settings_file)

    assert "min_demolished_seconds = 2.0\n" in settings_file.read_text(encoding="utf-8")


def test_saving_keeps_a_literal_string_literal(settings_file):
    text = settings_file.read_text(encoding="utf-8").replace('renders = "data/renders"', r"renders = 'C:\renders'")
    settings_file.write_text(text, encoding="utf-8")

    save_settings(changed(folders={"renders": r"D:\autohighlights\renders"}), settings_version(settings_file),
                  settings_file)

    assert r"renders = 'D:\autohighlights\renders'" in settings_file.read_text(encoding="utf-8")


def test_saving_keeps_the_file_s_line_endings(settings_file):
    settings_file.write_bytes(settings_file.read_bytes().replace(b"\n", b"\r\n"))

    save_settings(changed(editor={"crf": 18}), settings_version(settings_file), settings_file)

    content = settings_file.read_bytes()
    assert b"crf = 18\r\n" in content
    assert b"\n" not in content.replace(b"\r\n", b"")


def test_saving_removes_unknown_settings_and_adds_missing_ones(settings_file):
    text = settings_file.read_text(encoding="utf-8")
    text = text.replace("days_back = 7\n", "day_back = 7\n").replace("[metadata.moment]", "[metadata.old]")
    settings_file.write_text(text, encoding="utf-8")

    save_settings(SETTINGS.model_dump(), settings_version(settings_file), settings_file)

    assert check_settings(read_settings_file(settings_file)) == SETTINGS
    assert "day_back" not in settings_file.read_text(encoding="utf-8")


def test_saving_refuses_invalid_settings_and_leaves_the_file_as_it_is(settings_file):
    content = settings_file.read_bytes()
    values = changed(editor={"crf": 60})
    del values["uploader"]["slots"]

    with pytest.raises(SettingsError) as error:
        save_settings(values, settings_version(settings_file), settings_file)

    assert error.value.problems == (
        "editor.crf in settings.toml: Input should be less than or equal to 51.",
        "uploader.slots in settings.toml: missing. Copy it from settings.example.toml.",
    )
    assert settings_file.read_bytes() == content


def test_saving_refuses_to_undo_a_change_made_since_the_settings_were_read(settings_file):
    _, version = editable_settings(settings_file)
    edited = settings_file.read_text(encoding="utf-8").replace("crf = 20", "crf = 22")
    settings_file.write_text(edited, encoding="utf-8")

    with pytest.raises(SettingsChanged, match=r"^settings\.toml changed since you loaded it"):
        save_settings(changed(editor={"preset": "slow"}), version, settings_file)

    assert settings_file.read_text(encoding="utf-8") == edited


def test_saving_creates_the_file_from_the_example_with_its_comments(tmp_path):
    path = tmp_path / "settings.toml"
    values, version = editable_settings(path)

    assert save_settings(values, version, path) == settings_version(path)
    assert path.read_bytes() == EXAMPLE_FILE.read_bytes()


def test_saving_refuses_to_create_a_file_created_since_the_settings_were_read(tmp_path, settings_file):
    with pytest.raises(SettingsChanged):
        save_settings(SETTINGS.model_dump(), "", settings_file)


def test_the_texts_of_a_top_must_fit_youtube_with_as_many_goals_as_it_has():
    raw = copy.deepcopy(EXAMPLE_SETTINGS)
    raw["top"]["goals"] = 40

    with pytest.raises(SettingsError) as error:
        check_settings(raw)

    assert error.value.problems == (
        "the file in settings.toml: metadata.top: the description of 40 goals would be longer than YouTube's 5000 "
        "bytes with names of 32 characters.",)
