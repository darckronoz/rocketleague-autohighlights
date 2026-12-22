import pytest

from autohighlights_common.matches import PRIVATE_PLAYLIST, RANKED_PLAYLIST
from autohighlights_common.settings import MetadataJobSettings, fill
from autohighlights_common.testing import example_settings

from errors import MetadataFailed
from llm import LlmError
from short_writer import ShortDraft, ShortFacts, write_short_text
from writer import KINDS, RETRY_WAIT_SECONDS, TITLES

SETTINGS = example_settings(MetadataJobSettings)
SHORTS = SETTINGS.metadata.shorts
CAPTION = "{name} no perdona en esta partida 🔥 ¡Síguenos para ver más!"
DRAFT = ShortDraft(titles=["{name} no tiene freno"] * TITLES, caption=CAPTION)
FACTS = ShortFacts("SirRex", 2, RANKED_PLAYLIST)
LONG_NAME = "TheVeryLongName17"


def settings_with(**changes) -> MetadataJobSettings:
    metadata = SETTINGS.metadata.model_copy(update={"shorts": SHORTS.model_copy(update=changes)})
    return SETTINGS.model_copy(update={"metadata": metadata})


class FakeLlm:
    """Answers each question with the next of `answers`, and raises it if it is an error."""

    def __init__(self, *answers: ShortDraft | LlmError):
        self.answers = list(answers)
        self.asked: list[tuple[str, str]] = []
        self.waits: list[float] = []

    def __call__(self, instructions: str, question: str) -> ShortDraft:
        self.asked.append((instructions, question))
        answer = self.answers.pop(0)
        if isinstance(answer, LlmError):
            raise answer
        return answer

    def write(self, facts: ShortFacts = FACTS, used_titles=(), settings: MetadataJobSettings = SETTINGS):
        return write_short_text(facts, used_titles, settings, self, self.waits.append)


def no_answer(settings: MetadataJobSettings = SETTINGS) -> FakeLlm:
    return FakeLlm(*[LlmError("Ollama gave no answer")] * (settings.metadata.llm.retries + 1))


def test_the_llm_s_title_and_caption_go_on_every_platform_with_its_own_hashtags():
    text = FakeLlm(DRAFT).write()

    caption = "SirRex no perdona en esta partida 🔥 ¡Síguenos para ver más!"
    assert text.title == "SirRex no tiene freno"
    assert text.youtube_description == f"{caption}\n\n#RocketLeague #Shorts #SSL #RL"
    assert text.instagram_caption == f"SirRex no tiene freno\n\n{caption}\n\n#RocketLeague #Reels #SSL #Gaming"
    assert text.tiktok_caption == f"SirRex no tiene freno\n\n{caption}\n\n#RocketLeague #SSL #fyp #gaming"
    assert text.warning is None


def test_a_name_too_long_for_a_title_shows_as_the_stand_in_there_but_not_in_the_caption():
    draft = ShortDraft(titles=["{name} no tiene freno", "Nadie para a {name}"] + ["x {name}"] * (TITLES - 2),
                       caption=CAPTION)

    titles = {FakeLlm(draft).write(ShortFacts(LONG_NAME, 2, RANKED_PLAYLIST), used_titles={"x un PRO"}).title for _ in range(30)}
    text = FakeLlm(DRAFT).write(ShortFacts(LONG_NAME, 2, RANKED_PLAYLIST))

    assert titles == {"Un PRO no tiene freno", "Nadie para a un PRO"}
    assert text.instagram_caption.startswith(f"Un PRO no tiene freno\n\n{LONG_NAME} no perdona en esta partida")
    assert text.youtube_description.startswith(f"{LONG_NAME} no perdona")


def test_a_name_of_16_characters_still_shows_in_the_title():
    assert FakeLlm(DRAFT).write(ShortFacts("x" * 16, 2, RANKED_PLAYLIST)).title == f"{'x' * 16} no tiene freno"


def test_the_llm_is_told_only_the_goals_of_one_match_and_the_stand_in_never_the_name():
    llm = FakeLlm(DRAFT)
    llm.write()

    [(instructions, question)] = llm.asked
    assert 'in the language "es"' in instructions
    assert 'it may\n  become "un PRO"' in instructions
    assert KINDS[RANKED_PLAYLIST] in instructions
    assert 'it becomes\n  "ranked 2v2"' in instructions
    assert ", ".join(SETTINGS.metadata.ranked.banned_words) in instructions
    assert "- goals by {name} in the short: 2\n" in question
    assert "matches" not in question
    assert "SirRex" not in instructions + question


@pytest.mark.parametrize("goals, phrases", [(1, SHORTS.one_goal_phrases), (3, SHORTS.several_goals_phrases)])
def test_the_llm_s_examples_are_titles_for_a_short_like_this_one(goals, phrases):
    llm = FakeLlm(DRAFT)
    llm.write(ShortFacts("SirRex", goals, RANKED_PLAYLIST))

    examples = llm.asked[0][1].split("Examples of titles, for the style:\n")[1].split("\n\n")[0].splitlines()
    assert len(examples) == 8
    assert {example.removeprefix("- ") for example in examples} <= set(phrases)
    assert SHORTS.caption in llm.asked[0][1]


@pytest.mark.parametrize("draft", [
    ShortDraft(titles=["{name} #golazo"] + ["{name} no tiene freno"] * (TITLES - 1), caption=CAPTION),
    ShortDraft(titles=DRAFT.titles, caption="{name} la mete #RL"),
    ShortDraft(titles=["El doble toque de {name}"] * TITLES, caption=CAPTION),
    ShortDraft(titles=DRAFT.titles, caption="El récord de {name}. ¡Síguenos!"),
    ShortDraft(titles=["{name} y sus 5 goles"] * TITLES, caption=CAPTION),
    ShortDraft(titles=["{name} lo dejó 2-1"] * TITLES, caption=CAPTION),
    ShortDraft(titles=DRAFT.titles, caption="{name} 🔥 " + "é" * 2000),
    ShortDraft(titles=DRAFT.titles, caption=SHORTS.caption),
])
def test_asks_again_at_once_when_the_text_claims_or_holds_what_it_can_t(draft, capsys):
    llm = FakeLlm(draft, DRAFT)

    assert llm.write().title == "SirRex no tiene freno"
    assert len(llm.asked) == 2
    assert llm.waits == []
    assert "Try 1: " in capsys.readouterr().out


def test_a_caption_too_long_for_one_platform_is_refused_with_why(capsys):
    draft = ShortDraft(titles=DRAFT.titles, caption="{name} " + "🔥" * 980)

    FakeLlm(draft, DRAFT).write()

    assert ("Try 1: the Instagram caption is longer than 2000 characters; the TikTok caption is longer than 2000 "
            "characters") in capsys.readouterr().out


@pytest.mark.parametrize("goals, phrases", [(1, SHORTS.one_goal_phrases), (3, SHORTS.several_goals_phrases)])
def test_the_text_comes_from_the_settings_list_that_fits_after_the_last_retry(goals, phrases):
    llm = no_answer()

    text = llm.write(ShortFacts("SirRex", goals, RANKED_PLAYLIST))

    assert text.title in {fill(phrase, name="SirRex", goals=goals, mode="ranked 2v2") for phrase in phrases}
    caption = fill(SHORTS.caption, name="SirRex", mode="ranked 2v2")
    assert text.youtube_description == f"{caption}\n\n#RocketLeague #Shorts #SSL #RL"
    assert text.warning.startswith("The title and caption come from settings.toml: the LLM gave nothing usable in "
                                   "4 tries. The last one: Ollama gave no answer")
    assert llm.waits == [RETRY_WAIT_SECONDS] * 3


def test_the_settings_titles_repeat_none_the_shorts_had_while_one_is_left():
    settings = settings_with(several_goals_phrases=["{goals} goles de {name}", "{name} marca {goals} veces"])

    assert no_answer().write(used_titles={"2 goles de SirRex"}, settings=settings).title == "SirRex marca 2 veces"


def test_the_settings_titles_start_with_the_stand_in_with_a_capital():
    settings = settings_with(several_goals_phrases=["{name} imparable con {goals} goles"])

    assert no_answer().write(ShortFacts(LONG_NAME, 3, RANKED_PLAYLIST), settings=settings).title == "Un PRO imparable con 3 goles"


def test_a_short_whose_settings_text_does_not_fit_either_fails():
    with pytest.raises(MetadataFailed, match="the text of settings.toml doesn't fit: the Instagram caption is longer"):
        no_answer().write(ShortFacts("x" * 1990, 1, RANKED_PLAYLIST))


PRIVATE = ShortFacts("SirRex", 2, PRIVATE_PLAYLIST)


def test_a_private_short_gets_the_hashtags_of_private_matches_and_its_mode():
    draft = ShortDraft(titles=["{name} rompe el {mode}"] * TITLES, caption="Aprende a definir como {name} en {mode}.")

    text = FakeLlm(draft).write(PRIVATE)

    assert text.title == "SirRex rompe el SSL 2v2"
    assert text.youtube_description == ("Aprende a definir como SirRex en SSL 2v2.\n\n"
                                        "#RocketLeague #Shorts #SSL #RL")
    assert text.tiktok_caption.endswith("#RocketLeague #SSL #fyp #gaming")


def test_the_llm_is_told_what_a_private_match_is_and_what_is_false_of_it():
    llm = FakeLlm(DRAFT)

    llm.write(PRIVATE)

    [(instructions, _)] = llm.asked
    assert KINDS[PRIVATE_PLAYLIST] in instructions
    assert 'it becomes\n  "SSL 2v2"' in instructions
    assert ", ".join(SETTINGS.metadata.private.banned_words) in instructions


@pytest.mark.parametrize("draft", [
    ShortDraft(titles=["{name} domina el ranked"] * TITLES, caption=CAPTION),
    ShortDraft(titles=["{name} domina la clasificatoria"] * TITLES, caption=CAPTION),
    ShortDraft(titles=DRAFT.titles, caption="{name} la mete en la final. ¡Síguenos!"),
])
def test_a_private_short_never_says_what_is_false_of_a_private_lobby(draft, capsys):
    llm = FakeLlm(draft, DRAFT)

    llm.write(PRIVATE)

    assert len(llm.asked) == 2
    assert "it has banned words" in capsys.readouterr().out


def test_a_short_s_kind_of_match_written_out_counts_as_mode():
    draft = ShortDraft(titles=["{name} rompe el SSL 2v2"] * TITLES, caption="Define como {name} en SSL 2v2.")

    text = FakeLlm(draft).write(PRIVATE)

    assert text.title == "SirRex rompe el SSL 2v2"
    assert text.youtube_description.startswith("Define como SirRex en SSL 2v2.")


@pytest.mark.parametrize("playlist", [RANKED_PLAYLIST, PRIVATE_PLAYLIST])
def test_a_short_may_say_ssl_as_its_players_are(playlist):
    draft = ShortDraft(titles=["Así se juega en SSL, por {name}"] * TITLES, caption=CAPTION)

    assert FakeLlm(draft).write(ShortFacts("SirRex", 2, playlist)).title == "Así se juega en SSL, por SirRex"


def test_the_settings_text_of_a_private_short_has_its_mode_and_hashtags():
    text = no_answer().write(PRIVATE)

    caption = fill(SHORTS.caption, name="SirRex", mode="SSL 2v2")
    assert text.youtube_description == f"{caption}\n\n#RocketLeague #Shorts #SSL #RL"
    assert text.title in {fill(phrase, name="SirRex", goals=2, mode="SSL 2v2")
                          for phrase in SHORTS.several_goals_phrases}
