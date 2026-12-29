import json
import tomllib
from datetime import datetime, time, timedelta, timezone

import pytest
from pydantic import ValidationError

from autohighlights_common.jobs import ORCHESTRATOR_HINT, JobExit
from autohighlights_common.matches import Eligibility, Player
from autohighlights_common.settings import (
    JOB_SETTINGS,
    ChannelSettings,
    EditorJobSettings,
    EditorSettings,
    LlmSettings,
    MetadataSettings,
    MomentRules,
    OverlayTexts,
    RendererSettings,
    ScraperJobSettings,
    ScraperSettings,
    ShortsMetadataSettings,
    ShortsSettings,
    TopMetadataSettings,
    TopSettings,
    UploaderSettings,
    check_placeholders,
    describe_errors,
    fill,
    utf16_length,
)
from autohighlights_common.testing import EXAMPLE_FILE, example_settings

EXAMPLE = tomllib.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))


def example(section: str) -> dict:
    return json.loads(json.dumps(EXAMPLE[section]))


def problems(model: type, data: dict) -> list[str]:
    with pytest.raises(ValidationError) as error:
        model.model_validate(data)
    return describe_errors(error.value)


@pytest.mark.parametrize("model, section", [
    (ChannelSettings, "channel"), (ScraperSettings, "scraper"), (RendererSettings, "renderer"),
    (EditorSettings, "editor"), (MetadataSettings, "metadata"), (UploaderSettings, "uploader"),
    (ShortsSettings, "shorts"), (TopSettings, "top"),
])
def test_the_example_settings_are_valid(model, section):
    model.model_validate(EXAMPLE[section])


def test_every_setting_is_required_and_unknown_ones_are_refused():
    data = example("scraper")
    del data["days_back"]
    data["day_back"] = 7

    assert problems(ScraperSettings, data) == ["days_back: Field required", "day_back: Extra inputs are not permitted"]


@pytest.mark.parametrize("changes, error", [
    ({"min_video_minutes": 15}, "min_video_minutes (15) must be less than max_video_minutes (15)"),
    ({"min_matches": 5}, "min_matches (5) must not be more than max_matches (4)"),
    ({"min_match_seconds": 450}, "2 matches of at least 450 s don't fit in max_video_minutes (15)"),
])
def test_the_scraper_s_settings_leave_room_for_a_video(changes, error):
    assert problems(ScraperSettings, example("scraper") | changes) == [error]


def test_the_scraper_reads_its_list_of_players_its_playlists_and_since():
    scraper = ScraperSettings.model_validate(example("scraper") | {
        "players": ["Zen | steam:76561198144145654", "  Joseph Mourinho|epic:0625AB  "],
        "playlists": ["private", "ranked-doubles"],
        "since": "2026-03-15",
    })

    assert scraper.listed_players == (Player("Zen", "steam", "76561198144145654"),
                                      Player("Joseph Mourinho", "epic", "0625AB"))
    assert scraper.listed_names == {("steam", "76561198144145654"): "Zen", ("epic", "0625AB"): "Joseph Mourinho"}
    assert scraper.since_time == datetime(2026, 3, 15, tzinfo=timezone.utc)
    assert scraper.eligibility == Eligibility(("steam:76561198144145654", "epic:0625AB"),
                                              ("private", "ranked-doubles"), datetime(2026, 3, 15, tzinfo=timezone.utc),
                                              120)


@pytest.mark.parametrize("change, error", [
    ({"players": []}, "players: List should have at least 1 item after validation, not 0"),
    ({"players": ["Zen steam:1"]},
     "players: 'Zen steam:1' must be \"name | platform:id\", such as \"Zen | steam:76561198144145654\""),
    ({"players": [" | steam:1"]},
     "players: ' | steam:1' must be \"name | platform:id\", such as \"Zen | steam:76561198144145654\""),
    ({"players": ["Zen | steam:"]},
     "players: 'Zen | steam:' must be \"name | platform:id\", such as \"Zen | steam:76561198144145654\""),
    ({"players": ["Zen | steam:1 2"]},
     "players: 'Zen | steam:1 2' must be \"name | platform:id\", such as \"Zen | steam:76561198144145654\""),
    ({"players": ["Zen | stem:1"]},
     "players: unknown platform 'stem' in 'Zen | stem:1'. Use one of: steam, epic, ps4, xbox, switch"),
    ({"players": ["Zen | steam:1", "Zen again | steam:1", "Dark | steam:2"]},
     "players: players appear more than once: steam:1"),
    ({"playlists": []}, "playlists: List should have at least 1 item after validation, not 0"),
    ({"playlists": ["private", "private"]}, "playlists: playlists appear more than once: private"),
    ({"since": "2026-02-30"}, "since: invalid date '2026-02-30'. Use YYYY-MM-DD, such as 2026-01-01"),
    ({"since": "2026-1-01"}, "since: invalid date '2026-1-01'. Use YYYY-MM-DD, such as 2026-01-01"),
    ({"since": ""}, "since: invalid date ''. Use YYYY-MM-DD, such as 2026-01-01"),
])
def test_the_scraper_refuses_a_wrong_list_of_players_playlists_or_since(change, error):
    assert problems(ScraperSettings, example("scraper") | change) == [error]


@pytest.mark.parametrize("playlist", ["", "ranked doubles", "Private", "ranked-standard", "hoops"])
def test_the_scraper_takes_only_the_playlists_the_texts_are_true_of(playlist):
    assert problems(ScraperSettings, example("scraper") | {"playlists": ["ranked-doubles", playlist]}) == [
        "playlists.1: Input should be 'private' or 'ranked-doubles'"]


def test_the_scraper_s_old_single_playlist_is_refused():
    data = example("scraper") | {"playlist": "ranked-doubles"}

    assert problems(ScraperSettings, data) == ["playlist: Extra inputs are not permitted"]


def test_the_scraper_exits_with_setup_on_an_invalid_list_of_players(monkeypatch, capsys):
    scraper = example("scraper") | {"players": ["Zen | stem:1"]}
    monkeypatch.setenv("SCRAPER_SETTINGS", json.dumps({"scraper": scraper}))

    with pytest.raises(SystemExit) as exited:
        ScraperJobSettings.from_env()

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip() == (
        "SCRAPER_SETTINGS is invalid: scraper.players: unknown platform 'stem' in 'Zen | stem:1'. Use one of: steam, "
        f"epic, ps4, xbox, switch. {ORCHESTRATOR_HINT}")


def test_values_are_taken_as_written():
    data = example("renderer")
    data["fps"] = "60"

    assert problems(RendererSettings, data) == ["fps: Input should be a valid integer"]


def test_a_whole_number_is_a_valid_decimal():
    data = example("editor")
    data["audio_fade_seconds"] = 1

    assert EditorSettings.model_validate(data).audio_fade_seconds == 1.0


def test_every_problem_is_listed_with_where_it_is():
    data = example("editor")
    data["crf"] = 60
    data["preset"] = "quick"
    data["texts"]["ranks"] = ["A", "B", "C"]

    assert problems(EditorSettings, data) == [
        "crf: Input should be less than or equal to 51",
        "preset: Input should be 'ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', "
        "'veryslow' or 'placebo'",
        "texts.ranks: List should have at least 4 items after validation, not 3",
    ]


@pytest.mark.parametrize("width, height", [(1920, 1200), (1921, 1080), (2560, 1441)])
def test_the_video_must_be_16_by_9_with_even_sides(width, height):
    data = example("renderer") | {"video_width": width, "video_height": height}

    assert problems(RendererSettings, data) == [
        f"The video size {width}x{height} must be 16:9 with even sides, such as 1280x720 or 2560x1440"]


def test_the_renderer_settings_give_the_longest_replay_in_seconds():
    renderer = RendererSettings.model_validate(EXAMPLE["renderer"])

    assert renderer.max_replay_seconds == 30 * 60


@pytest.mark.parametrize("text, allowed, required, error", [
    ("POV {nme}", {"name"}, {"name"}, "unknown placeholder {nme} in 'POV {nme}'. It can use: {name}"),
    ("AZUL {}", (), (), "unknown placeholder {} in 'AZUL {}'. It can use: none"),
    ("POV", {"name"}, {"name"}, "{name} is missing from 'POV'"),
    ("POV {name", {"name"}, (), "'POV {name' has a brace that is not part of a placeholder"),
])
def test_check_placeholders_refuses_what_the_job_could_not_fill_in(text, allowed, required, error):
    with pytest.raises(ValueError, match=error.replace("{", r"\{").replace("}", r"\}").replace("(", r"\(")):
        check_placeholders(text, allowed, required)


def test_fill_fills_each_placeholder_named_once_and_keeps_the_others():
    assert fill("{name} vs {rival} en {mode}", name="{rival}", rival="Zen") == "{rival} vs Zen en {mode}"


def test_check_placeholders_takes_the_allowed_placeholders_as_often_as_needed():
    assert check_placeholders("RANKED {size}V{size}", {"size"}) == "RANKED {size}V{size}"


def test_each_playlist_has_its_own_intro_header():
    texts = OverlayTexts.model_validate(example("editor")["texts"])

    assert texts.headers == {"ranked-doubles": "RANKED {size}V{size}", "private": "SSL {size}V{size}"}
    assert problems(OverlayTexts, example("editor")["texts"] | {"private_header": "PRIVADO {name}"}) == [
        "private_header: unknown placeholder {name} in 'PRIVADO {name}'. It can use: {size}"]


def test_overlay_texts_use_only_their_own_placeholders():
    data = example("editor")["texts"] | {"match_number": "PARTIDA", "blue_team": "AZUL {size}",
                                         "promise": "SUBIRÁS A {name}!"}

    assert problems(OverlayTexts, data) == [
        "match_number: {number} is missing from 'PARTIDA'",
        "blue_team: unknown placeholder {size} in 'AZUL {size}'. It can use: none",
        "promise: unknown placeholder {name} in 'SUBIRÁS A {name}!'. It can use: {rank}",
    ]


def titles(**changes) -> dict:
    """The example's metadata, with the lists of both tones' titles in `changes` changed."""
    data = example("metadata")
    for tone in ("titles", "bad_titles"):
        data[tone] |= changes
    return data


@pytest.mark.parametrize("field, phrase, error", [
    ("hooks", "Sin nombre", "{name} is missing from 'Sin nombre'"),
    ("hooks", "{name} y {name}", "{name} appears more than once in '{name} y {name}'"),
    ("hooks", "{name} <3", "YouTube refuses < and > in titles and descriptions: '{name} <3'"),
    ("hooks", "{name} " + "x" * 99, "'{name} " + "x" * 99 + "' is longer than YouTube's 100 characters with any name"),
    ("hooks", "{name} contra {rival}",
     "unknown placeholder {rival} in '{name} contra {rival}'. It can use: {mode}, {name}"),
    ("hooks", "{name} mete 5 goles", "'{name} mete 5 goles' has a number: a title's numbers come only from its "
                                     "placeholders"),
    ("rival", "{name} contra todos", "{rival} is missing from '{name} contra todos'"),
    ("teammate", "{name} y {rival} juntos",
     "unknown placeholder {rival} in '{name} y {rival} juntos'. It can use: {matches}, {mode}, {name}, {teammate}"),
    ("goals", "{name} mete goles en una partida", "{goals} is missing from '{name} mete goles en una partida'"),
    ("format", "{name}: {matches} partidas", "{mode} is missing from '{name}: {matches} partidas'"),
    ("saves", "Mira las {saves} salvadas de {name} en una partida",
     "'Mira las {saves} salvadas de {name} en una partida' has more than 2 words before {name}"),
])
def test_each_title_has_the_name_once_and_what_says_its_fact(field, phrase, error):
    assert problems(MetadataSettings, titles(**{field: [phrase]})) == [
        f"{tone}.{field}: {error}" for tone in ("titles", "bad_titles")]


def test_a_hook_may_have_the_name_anywhere():
    settings = MetadataSettings.model_validate(titles(hooks=["Cómo jugar como un PRO, por {name}"]))

    assert settings.titles.hooks == ["Cómo jugar como un PRO, por {name}"]


@pytest.mark.parametrize("field", ["hooks", "rival", "teammate", "goals", "saves", "flip_resets", "overtime", "format"])
def test_no_list_of_titles_is_empty(field):
    assert problems(MetadataSettings, titles(**{field: []})) == [
        f"{tone}.{field}: List should have at least 1 item after validation, not 0" for tone in ("titles", "bad_titles")]


@pytest.mark.parametrize("field, phrase, problem", [
    ("rival", "{name} y {rival}", "it doesn't say that {rival} is a rival, with a word of words.rival"),
    ("rival", "{name} contra {rival}, juntos", "it calls {rival} a teammate: juntos"),
    ("teammate", "{name} y {teammate}", "it doesn't say that {teammate} is a teammate, with a word of words.teammate"),
    ("teammate", "{name} con {teammate} contra todos", "it calls {teammate} a rival: contra"),
    ("goals", "{name} mete {goals} goles", "it doesn't say that the stat is of one match, with a word of "
                                           "words.one_match"),
    ("flip_resets", "{name}: {flip_resets} flip resets", "it doesn't say that the stat is of one match, with a word "
                                                         "of words.one_match"),
    ("overtime", "{name} hasta el final", "it doesn't say that the match went to overtime, with a word of "
                                          "words.overtime"),
    ("hooks", "{name} hasta la prórroga", "it says the match went to overtime (prórroga), which only an overtime "
                                          "title can"),
    ("format", "{name}: {matches} partidas de {mode} con prórroga",
     "it says the match went to overtime (prórroga), which only an overtime title can"),
])
def test_a_fact_title_says_its_fact_the_way_it_is(field, phrase, problem):
    [error] = problems(MetadataSettings, titles(**{field: [phrase]}))

    assert f"titles.{field}: {phrase!r}: {problem}" in error
    assert f"bad_titles.{field}: {phrase!r}: {problem}" in error


def test_a_word_is_never_both_rival_and_teammate():
    data = example("metadata")
    data["words"]["teammate"] = [*data["words"]["teammate"], "Contra"]

    assert problems(MetadataSettings, data) == ["words: words are both rival and teammate: Contra"]


@pytest.mark.parametrize("phrase, banned", [
    ("{name} rompe el ranked", "ranked"),
    ("{name} en clasificatoria", "clasificatoria"),
    ("{name} llega a la final", "final"),
    ("Espera al final: {name}", "final"),
    ("El nuevo nivel de {name}", "nuevo"),
])
def test_the_titles_are_for_every_playlist_and_say_what_only_one_can_with_mode(phrase, banned):
    assert problems(MetadataSettings, titles(hooks=[phrase])) == [
        "the titles, the learning text, the match list and the shorts' text are for every playlist, and have words "
        f"that are banned for one: {banned}. Use {{mode}} for what is true of only one"]


def test_hoy_is_allowed():
    assert MetadataSettings.model_validate(titles(hooks=["A {name} hoy no le salió nada"]))


@pytest.mark.parametrize("kind, change, error", [
    ("private", {"mode": "ranked privado"}, "private: the mode and the hashtags have words of its banned_words: ranked"),
    ("private", {"youtube_hashtags": ["#Ranked"]},
     "private: the mode and the hashtags have words of its banned_words: ranked"),
    ("ranked", {"mode": "{size}v{size}"},
     "ranked.mode: unknown placeholder {size} in '{size}v{size}'. It can use: none"),
    ("ranked", {"mode": ""}, "ranked.mode: String should have at least 1 character"),
])
def test_each_kind_of_match_says_only_what_is_true_of_it(kind, change, error):
    data = example("metadata")
    data[kind] |= change

    assert problems(MetadataSettings, data) == [error]


def test_a_kind_s_mode_and_hashtags_never_have_a_banned_word():
    data = example("metadata")
    data["ranked"]["mode"] = "ranked nuevo"

    assert problems(MetadataSettings, data) == ["the modes and hashtags have words of llm.banned_words: nuevo"]


def test_the_metadata_settings_give_each_playlist_its_kind():
    settings = MetadataSettings.model_validate(example("metadata"))

    assert {playlist: kind.mode for playlist, kind in settings.kinds.items()} == {
        "ranked-doubles": "ranked 2v2", "private": "SSL 2v2"}


@pytest.mark.parametrize("change, error", [
    ({"fact_title_one_in": 0}, "fact_title_one_in: Input should be greater than or equal to 1"),
    ({"months": ["enero"] * 11}, "months: List should have at least 12 items after validation, not 11"),
    ({"months": ["{month}"] * 12}, "months: unknown placeholder {month} in '{month}'. It can use: none"),
    ({"match_line": "{start} {team} vs. {opponents}"},
     "match_line: {month}, {year} is missing from '{start} {team} vs. {opponents}'"),
    ({"match_line": "{start} {team} vs. {opponents} ({month} {year}) {score}"},
     "match_line: unknown placeholder {score} in '{start} {team} vs. {opponents} ({month} {year}) {score}'. It can "
     "use: {month}, {number}, {opponents}, {start}, {team}, {year}"),
    ({"match_line": "{start}\n{team} vs. {opponents} {month} {year}"},
     "match_line: '{start}\\n{team} vs. {opponents} {month} {year}' must be one line"),
    ({"matches_heading": "<b>Partidas</b>"},
     "matches_heading: YouTube refuses < and > in titles and descriptions: '<b>Partidas</b>'"),
    ({"standout": {"goals": 0, "saves": 5, "flip_resets": 10}},
     "standout.goals: Input should be greater than or equal to 1"),
])
def test_the_description_s_settings_say_what_a_line_needs(change, error):
    assert problems(MetadataSettings, example("metadata") | change) == [error]


@pytest.mark.parametrize("model", ["gemma4:e4b", "qwen3.5:4b", "hf.co/bartowski/gemma-GGUF:Q4_K_M"])
def test_the_llm_s_model_is_a_name_ollama_takes(model):
    assert LlmSettings.model_validate(example("metadata")["llm"] | {"model": model}).model == model


@pytest.mark.parametrize("model", ["", "gemma4 e4b", "--help", "gemma4:e4b; ls"])
def test_the_llm_s_model_is_not_anything_else(model):
    assert len(problems(LlmSettings, example("metadata")["llm"] | {"model": model})) == 1


def test_the_learning_text_fits_youtube_and_has_no_angle_brackets():
    long = example("metadata") | {"learning": "é" * 2501}
    tagged = example("metadata") | {"learning": "<b>Hola</b>"}
    placeholder = example("metadata") | {"learning": "Aprende de {rival}"}

    assert problems(MetadataSettings, long) == ["learning: the learning text is longer than YouTube's 5000 bytes"]
    assert problems(MetadataSettings, tagged) == [
        "learning: YouTube refuses < and > in titles and descriptions: '<b>Hola</b>'"]
    assert problems(MetadataSettings, placeholder) == [
        "learning: unknown placeholder {rival} in 'Aprende de {rival}'. It can use: {mode}, {name}"]


def test_the_title_ending_leaves_room_for_a_title():
    data = example("metadata") | {"title_ending": "x" * 100}

    assert problems(MetadataSettings, data) == [
        "title_ending: the ending leaves no room for a title in YouTube's 100 characters"]


@pytest.mark.parametrize("badge", ["../ssl.png", "assets/ssl.png", "assets\\ssl.png", ".."])
def test_the_badge_is_a_file_name_in_the_assets_folder(badge):
    data = example("metadata") | {"badge": badge}

    assert len(problems(MetadataSettings, data)) == 1


def test_the_thumbnail_is_16_by_9():
    data = example("metadata") | {"thumbnail_width": 1280, "thumbnail_height": 700}

    assert problems(MetadataSettings, data) == [
        "The thumbnail size 1280x700 must be 16:9 with even sides, such as 1280x720 or 2560x1440"]


def short_texts(**changes) -> dict:
    return example("metadata")["shorts"] | changes


@pytest.mark.parametrize("field, phrase, error", [
    ("one_goal_phrases", "Sin nombre", "{name} is missing from 'Sin nombre'"),
    ("one_goal_phrases", "{name} y {name}", "{name} appears more than once in '{name} y {name}'"),
    ("one_goal_phrases", "{goals} de {name}",
     "unknown placeholder {goals} in '{goals} de {name}'. It can use: {mode}, {name}"),
    ("one_goal_phrases", "{name} en {matches}",
     "unknown placeholder {matches} in '{name} en {matches}'. It can use: {mode}, {name}"),
    ("several_goals_phrases", "{name} en {matches}",
     "unknown placeholder {matches} in '{name} en {matches}'. It can use: {goals}, {mode}, {name}"),
    ("several_goals_phrases", "{name} <3", "YouTube refuses < and > in titles and descriptions: '{name} <3'"),
    ("several_goals_phrases", "{name} #gol", "hashtags go in the hashtag lists, not in '{name} #gol'"),
])
def test_each_list_of_short_titles_has_the_name_once_and_only_what_its_shorts_show(field, phrase, error):
    assert problems(ShortsMetadataSettings, short_texts(**{field: [phrase]})) == [f"{field}: {error}"]


def test_the_short_titles_of_several_goals_may_say_how_many():
    settings = ShortsMetadataSettings.model_validate(short_texts(several_goals_phrases=["{goals} de {name}"]))

    assert settings.phrases[-1] == "{goals} de {name}"


@pytest.mark.parametrize("key", ["one_match_phrases", "several_matches_phrases"])
def test_the_lists_of_shorts_from_several_matches_are_gone(key):
    assert problems(ShortsMetadataSettings, short_texts(**{key: ["{name}"]})) == [
        f"{key}: Extra inputs are not permitted"]


def metadata_with_shorts(**changes) -> dict:
    data = example("metadata")
    data["shorts"] = short_texts(**changes)
    return data


def test_every_short_title_fits_with_the_longest_name_and_mode_it_shows():
    # With a name of 16 characters and the longest mode, "ranked 2v2", of 10, and 2 spaces: 28 of the 100.
    fits = "{name} {mode} " + "x" * 72
    longer = "{name} {mode} " + "x" * 73

    MetadataSettings.model_validate(metadata_with_shorts(one_goal_phrases=[fits]))
    assert problems(MetadataSettings, metadata_with_shorts(one_goal_phrases=[longer])) == [
        f"the shorts' '{longer}' would be longer than YouTube's 100 characters with a name of 16 characters"]
    assert problems(MetadataSettings, metadata_with_shorts(one_goal_phrases=[fits], name_stand_in="un PRO" * 3)) == [
        f"the shorts' '{fits}' would be longer than YouTube's 100 characters with a name of 18 characters"]


def test_the_short_caption_fits_every_platform_with_the_longest_title_and_name():
    # A 16-character title, a blank line, a 32-character name and the é, a blank line and #RL: 55 units and the é.
    phrases = {field: ["{name}"] for field in ("one_goal_phrases", "several_goals_phrases")}
    data = metadata_with_shorts(**phrases)
    for kind in ("ranked", "private"):
        data[kind] |= {"instagram_hashtags": ["#RL"], "tiktok_hashtags": ["#RL"]}

    MetadataSettings.model_validate(data | {"shorts": data["shorts"] | {"caption": "{name}" + "é" * 1945}})
    assert problems(MetadataSettings, data | {"shorts": data["shorts"] | {"caption": "{name}" + "é" * 1946}}) == [
        "; ".join(f"the {platform} caption of a {playlist} short would be longer than 2000 characters with the longest "
                  "title" for playlist in ("ranked-doubles", "private") for platform in ("instagram", "tiktok"))
        + ", and a name of 32 characters"]


def test_the_short_youtube_description_fits_with_its_kind_s_hashtags():
    data = metadata_with_shorts(caption="{name}" + "é" * 950)
    for kind in ("ranked", "private"):
        data[kind] |= {"instagram_hashtags": [], "tiktok_hashtags": []}
    data["private"]["youtube_hashtags"] = ["#" + "x" * 3100]

    assert problems(MetadataSettings, data) == [
        "the YouTube description of a private short would be longer than YouTube's 5000 bytes, and a name of 32 "
        "characters"]


@pytest.mark.parametrize("change, error", [
    ({"caption": "Mira <esto>"}, "caption: YouTube refuses < and > in titles and descriptions: 'Mira <esto>'"),
    ({"caption": "Gol de {name} #RL"}, "caption: hashtags go in the hashtag lists, not in 'Gol de {name} #RL'"),
    ({"caption": "{goals} goles"},
     "caption: unknown placeholder {goals} in '{goals} goles'. It can use: {mode}, {name}"),
    ({"name_stand_in": "{name}"}, "name_stand_in: unknown placeholder {name} in '{name}'. It can use: none"),
    ({"name_stand_in": ""}, "name_stand_in: String should have at least 1 character"),
    ({"max_name_length": 0}, "max_name_length: Input should be greater than or equal to 1"),
])
def test_the_short_caption_and_stand_in_are_plain_text(change, error):
    assert problems(ShortsMetadataSettings, short_texts(**change)) == [error]


@pytest.mark.parametrize("hashtags, error", [
    (["#a", "#b", "#c", "#d", "#e"], "List should have at most 4 items after validation, not 5"),
    (["RocketLeague"], "'RocketLeague' must be # and then letters, digits or underscores"),
    (["#Rocket League", "#"], "'#Rocket League', '#' must be # and then letters, digits or underscores"),
    (["#RL", "#rl"], "hashtags appear more than once: #RL, #rl"),
])
def test_each_platform_takes_up_to_4_real_hashtags(hashtags, error):
    for field in ("youtube_hashtags", "instagram_hashtags", "tiktok_hashtags"):
        data = example("metadata")
        data["private"][field] = hashtags

        assert problems(MetadataSettings, data) == [f"private.{field}: {error}"]


def test_a_hashtag_may_have_letters_of_any_language():
    data = example("metadata")
    data["ranked"]["tiktok_hashtags"] = ["#Fútbol_2"]

    assert MetadataSettings.model_validate(data).ranked.tiktok_hashtags == ["#Fútbol_2"]


def test_the_short_texts_never_have_a_banned_word():
    data = metadata_with_shorts(one_goal_phrases=["El doble toque de {name}"], caption="Un récord de {name}")

    assert problems(MetadataSettings, data) == [
        "the titles, the learning text, the match list and the shorts' text are for every playlist, and have words "
        "that are banned for one: doble toque, récord. Use {mode} for what is true of only one"]


@pytest.mark.parametrize("change, error", [
    ({"min_seconds": 61, "max_seconds": 60}, "min_seconds (61) must not be more than max_seconds (60)"),
    ({"min_seconds": 0}, "min_seconds: Input should be greater than or equal to 1"),
    ({"max_seconds": 61}, "max_seconds: Input should be less than or equal to 60"),
    ({"min_seconds": 10, "max_seconds": 14},
     "a play of seconds_before (12) and seconds_after (3) must fit in max_seconds (14)"),
    ({"seconds_before": 45.5, "seconds_after": 15}, "a play of seconds_before (45.5) and seconds_after (15) must fit "
                                                     "in max_seconds (60)"),
    ({"min_build_up_seconds": 12.5}, "min_build_up_seconds (12.5) must not be more than seconds_before (12)"),
    ({"min_seconds": 15, "max_seconds": 15, "min_build_up_seconds": 11.5},
     "the shortest play, of min_build_up_seconds (11.5) and seconds_after (3), must be at least 1 s under max_seconds "
     "(15)"),
    ({"seconds_after": 0}, "seconds_after: Input should be greater than 0"),
    ({"previous_goal_gap_seconds": -1}, "previous_goal_gap_seconds: Input should be greater than or equal to 0"),
    ({"max_fps": 61}, "max_fps: Input should be less than or equal to 60"),
    ({"max_fps": 23}, "max_fps: Input should be greater than or equal to 24"),
    ({"label": "POV {player}"}, "label: unknown placeholder {player} in 'POV {player}'. It can use: {name}"),
    ({"label": "{name} }"}, "label: '{name} }' has a brace that is not part of a placeholder"),
    ({"safe_top_percent": 26}, "safe_top_percent: Input should be less than or equal to 25"),
    ({"safe_side_percent": -1}, "safe_side_percent: Input should be greater than or equal to 0"),
    ({"crf": 52}, "crf: Input should be less than or equal to 51"),
    ({"preset": "fastest"}, "preset: Input should be 'ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', "
                            "'slow', 'slower', 'veryslow' or 'placebo'"),
    ({"audio_bitrate_kbps": 16}, "audio_bitrate_kbps: Input should be greater than or equal to 32"),
    ({"audio_fade_seconds": 0}, "audio_fade_seconds: Input should be greater than 0"),
    ({"audio_fade_seconds": 1.5}, "audio_fade_seconds: Input should be less than or equal to 1"),
    ({"max_attempts": 0}, "max_attempts: Input should be greater than or equal to 1"),
])
def test_the_shorts_settings_keep_each_play_and_the_short_in_their_limits(change, error):
    assert problems(ShortsSettings, example("shorts") | change) == [error]


def test_a_play_may_fill_the_whole_short_if_it_can_be_shortened():
    shorts = ShortsSettings.model_validate(example("shorts") | {"min_seconds": 15, "max_seconds": 15,
                                                                "min_build_up_seconds": 11})

    assert (shorts.seconds_before + shorts.seconds_after, shorts.min_build_up_seconds) == (15, 11)


@pytest.mark.parametrize("label", ["", "{name}", "POV {name}", "SSL"])
def test_the_short_s_label_may_have_the_name_or_be_empty(label):
    assert ShortsSettings.model_validate(example("shorts") | {"label": label}).label == label


@pytest.mark.parametrize("width, height", [(1080, 1922), (1081, 1922), (1200, 1920)])
def test_the_short_must_be_9_by_16_with_even_sides(width, height):
    data = example("shorts") | {"width": width, "height": height}

    assert problems(ShortsSettings, data) == [
        f"The short's size {width}x{height} must be 9:16 with even sides, such as 720x1280 or 1080x1920"]


def test_a_top_has_enough_goals_for_youtube_s_chapters():
    assert TopSettings.model_validate(example("top") | {"goals": 3}).goals == 3
    assert problems(TopSettings, example("top") | {"goals": 2}) == [
        "goals: Input should be greater than or equal to 3"]


def test_a_top_picks_its_goals_from_at_least_as_many_as_it_shows():
    assert TopSettings.model_validate(example("top") | {"goals": 20, "goals_to_pick_from": 20}).goals_to_pick_from == 20
    assert "goals_to_pick_from (19) must be at least goals (20)" in problems(
        TopSettings, example("top") | {"goals": 20, "goals_to_pick_from": 19})[0]


@pytest.mark.parametrize("change, error", [
    ({"replay_seconds_before_hit": 0}, "replay_seconds_before_hit: Input should be greater than 0"),
    ({"replay_seconds_before_hit": 8.5}, "replay_seconds_before_hit: Input should be less than or equal to 8"),
    ({"slow_seconds_around": 0}, "slow_seconds_around: Input should be greater than 0"),
    ({"slow_seconds_around": 2.5}, "slow_seconds_around: Input should be less than or equal to 2"),
    ({"slow_seconds_before": 1.0}, "slow_seconds_before: Extra inputs are not permitted"),
])
def test_a_top_s_replay_has_its_limits(change, error):
    assert problems(TopSettings, example("top") | change) == [error]


TOP_TEXTS = EXAMPLE["metadata"]["top"]


@pytest.mark.parametrize("change, error", [
    ({"title": "Mejores goles"}, "title: {number} is missing from 'Mejores goles'"),
    ({"thumbnail_number": "#1"}, "thumbnail_number: {number} is missing from '#1'"),
    ({"title": "<{number}>"}, "title: YouTube refuses < and > in titles and descriptions: '<{number}>'"),
    ({"call": "Sigue a {name}"},
     "call: unknown placeholder {name} in 'Sigue a {name}'. It can use: {goals}, {number}"),
    ({"goal_line": "{start} Top {place}"}, "goal_line: {scorer} is missing from '{start} Top {place}'"),
    ({"goal_line": "Top {place}: {scorer} {start}"},
     "goal_line: 'Top {place}: {scorer} {start}' must be one line that starts with {start} and a space, as YouTube's "
     "chapters do"),
    ({"thumbnail_seconds_before": 0.0}, "thumbnail_seconds_before: Input should be greater than 0"),
])
def test_a_top_s_texts_say_only_what_they_can(change, error):
    assert problems(TopMetadataSettings, TOP_TEXTS | change) == [error]


def test_a_top_s_description_has_a_line_per_goal_between_the_intro_and_the_call():
    texts = TopMetadataSettings.model_validate(TOP_TEXTS | {"intro": "{goals} goles", "call": "Top {number}"})

    assert texts.description(7, [("0:00", [(2, "{place}")]), ("0:41", [(1, "Zen")])]) == (
        "2 goles\n\n0:00 Top 2: {place}\n0:41 Top 1: Zen\n\nTop 7")


def test_the_goals_that_share_a_chapter_go_on_one_line():
    texts = TopMetadataSettings.model_validate(TOP_TEXTS | {"intro": "{goals} goles", "call": "Fin"})

    assert texts.description(7, [("0:00", [(3, "Zen"), (2, "Dark")]), ("0:41", [(1, "Zen")])]) == (
        "3 goles\n\n0:00 Top 3: Zen + Top 2: Dark\n0:41 Top 1: Zen\n\nFin")


@pytest.mark.parametrize("change", [
    {"intro": "Desde el 0:30"}, {"call": "Mira\n12:05 esto"}, {"goal_line": "{start} Top {place}:00 {scorer}"},
])
def test_a_top_s_description_has_no_times_but_its_goals(change):
    (name, text), = change.items()

    assert problems(TopMetadataSettings, TOP_TEXTS | change) == [
        f"{name}: {text!r} has a time, which YouTube could take for a chapter"]


def test_a_top_s_texts_say_when_they_would_be_over_youtube_s_limits():
    texts = TopMetadataSettings.model_validate(TOP_TEXTS)
    assert texts.problems(20) == []
    assert texts.problems(40) == [
        "the description of 40 goals would be longer than YouTube's 5000 bytes with names of 32 characters"]

    # With the number 9999, 100 characters, and then 101.
    assert texts.model_copy(update={"title": "x" * 96 + "{number}"}).problems(20) == []
    assert texts.model_copy(update={"title": "x" * 97 + "{number}"}).problems(20) == [
        "title would be longer than YouTube's 100 characters with the number 9999"]


def test_the_ball_may_not_be_nearer_than_it_may_be_far():
    data = example("metadata")["moment"] | {"min_ball_distance": 900.0}

    assert problems(MomentRules, data) == [
        "min_ball_distance (900.0) must be less than max_ball_distance (900.0)"]


def test_the_upload_schedule_is_read_as_times_in_its_zone():
    uploader = UploaderSettings.model_validate(example("uploader") | {"slots": ["18:00", "09:30"],
                                                                         "shorts_slots": ["19:00", "10:00"]})

    assert uploader.zone.key == "America/Bogota"
    assert uploader.slot_times == (time(9, 30), time(18))
    assert uploader.shorts_slot_times == (time(10), time(19))
    assert uploader.lead == timedelta(minutes=120)


@pytest.mark.parametrize("change, error", [
    ({"timezone": "Mars/Base"}, "timezone: unknown time zone 'Mars/Base'. Use an IANA name such as America/Bogota"),
    ({"slots": ["12:00", "25:00"]}, "slots: invalid slot '25:00'. Use 24-hour times such as 12:00"),
    ({"slots": ["9:00"]}, "slots: invalid slot '9:00'. Use 24-hour times such as 12:00"),
    ({"slots": ["12:00", "12:00"]}, "slots: slots appear more than once: 12:00"),
    ({"slots": []}, "slots: List should have at least 1 item after validation, not 0"),
    ({"shorts_slots": ["10:00", "10:00"]}, "shorts_slots: slots appear more than once: 10:00"),
    ({"shorts_slots": []}, "shorts_slots: List should have at least 1 item after validation, not 0"),
    ({"max_uploads_in_24_hours": 0}, "max_uploads_in_24_hours: Input should be greater than or equal to 1"),
    ({"min_lead_minutes": -1}, "min_lead_minutes: Input should be greater than or equal to 0"),
    ({"category_id": "gaming"}, "category_id: String should match pattern '^\\d+$'"),
    ({"license": "mit"}, "license: Input should be 'youtube' or 'creativeCommon'"),
])
def test_the_uploader_settings_refuse_what_youtube_or_the_schedule_cannot_use(change, error):
    assert problems(UploaderSettings, example("uploader") | change) == [error]


@pytest.mark.parametrize("model", JOB_SETTINGS)
def test_a_job_reads_its_settings_back_from_the_json_the_orchestrator_passes(monkeypatch, model):
    settings = example_settings(model)
    monkeypatch.setenv(model.ENV, settings.model_dump_json())

    assert model.from_env() == settings


def test_a_job_exits_with_setup_when_its_settings_are_missing(monkeypatch, capsys):
    monkeypatch.delenv("EDITOR_SETTINGS", raising=False)

    with pytest.raises(SystemExit) as exited:
        EditorJobSettings.from_env()

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip() == f"EDITOR_SETTINGS is not set. {ORCHESTRATOR_HINT}"


def test_a_job_exits_with_setup_listing_every_problem_in_its_settings(monkeypatch, capsys):
    editor = example("editor") | {"crf": 99}
    monkeypatch.setenv("EDITOR_SETTINGS", json.dumps({"channel": {"language": "es"}, "scraper": example("scraper"),
                                                      "editor": editor, "shorts": example("shorts"), "x": 1}))

    with pytest.raises(SystemExit) as exited:
        EditorJobSettings.from_env()

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip() == (
        "EDITOR_SETTINGS is invalid: editor.crf: Input should be less than or equal to 51; "
        f"x: Extra inputs are not permitted. {ORCHESTRATOR_HINT}")


def test_each_job_reads_its_own_variable():
    assert [model.ENV for model in JOB_SETTINGS] == [
        "SCRAPER_SETTINGS", "RENDERER_SETTINGS", "EDITOR_SETTINGS", "METADATA_SETTINGS", "UPLOADER_SETTINGS"]


def test_utf16_length_counts_an_emoji_outside_the_basic_plane_as_2():
    assert utf16_length("gol ñ") == 5
    assert utf16_length("🔥") == 2
