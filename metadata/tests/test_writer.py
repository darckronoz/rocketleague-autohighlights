from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from autohighlights_common.matches import (
    PRIVATE_PLAYLIST,
    RANKED_PLAYLIST,
    Match,
    MatchPlayer,
    MatchStats,
    Player,
    PlayerStats,
    ProPlayer,
)
from autohighlights_common.settings import MAX_TITLE_LENGTH, MetadataJobSettings, fill
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

from errors import MetadataFailed
from facts import video_facts
from llm import LlmError
from writer import (
    KINDS,
    RETRY_WAIT_SECONDS,
    TITLES,
    Draft,
    Unusable,
    problem_in,
    title_problem,
    usable_text,
    write_text,
)

SETTINGS = example_settings(MetadataJobSettings)
METADATA = SETTINGS.metadata
LISTED = SETTINGS.scraper.listed_names
ENDING = METADATA.title_ending
DARK = ("steam", "76561198423103230")
ZEN = ("steam", "76561198144145654")
ATOW = ("steam", "76561198289610054")
WINNER = ProPlayer("Mohammed", *DARK, "blue", on_winning_team=True)
LOSER = replace(WINNER, on_winning_team=False)
DARK_STATS = PlayerStats(*DARK, "blue", score=734, goals=6, saves=4, shots=8, flip_resets=1)
STATS = MatchStats(overtime=False, players=(
    DARK_STATS,
    PlayerStats(*ATOW, "blue", score=300),
    PlayerStats(*ZEN, "orange", score=500),
    PlayerStats("epic", "4", "orange", score=200),
))
PLAYERS = (
    MatchPlayer("Mohammed", "blue", pov=True),
    MatchPlayer("AtowRL", "blue", platform=ATOW[0], platform_id=ATOW[1]),
    MatchPlayer("ZenRL", "orange", platform=ZEN[0], platform_id=ZEN[1]),
    MatchPlayer("Random", "orange", platform="epic", platform_id="4"),
)
PLAYED = datetime(2026, 11, 3, 22, tzinfo=UTC)
STARTS = [0, 312.4]
MATCHES = ("Partidas:\n"
           "0:00 Partida 1: Dark, Atow vs. Zen, Random (noviembre de 2026)\n"
           "5:13 Partida 2: Dark, Atow vs. Zen, Random (noviembre de 2026)")
LEARNING = "Aprende a rotar como {name} en {mode}. ¡Síguenos y no te pierdas nada!"
HOOK = "Nadie lee el juego como {name}"
HOOKS = Draft(titles=[HOOK] * TITLES, learning=LEARNING)
FACT = "{name} se mide contra {rival} en {mode}"
FACTS = Draft(titles=[FACT] * TITLES, learning=LEARNING)
BANNED = [*METADATA.llm.banned_words, *METADATA.ranked.banned_words]
# 1 / fact_title_one_in is a third: under it, a video gets a fact title.
FACT_STYLE, HOOK_STYLE = 0.33, 0.34


def video(player: ProPlayer = WINNER, stats: MatchStats | None = STATS, playlist: str | None = RANKED_PLAYLIST) -> Video:
    """A video whose first match is the one that counts."""
    first = Match(1, 7, uuid4(), "https://example/replay", player, PLAYERS, stats, playlist=playlist, played_at=PLAYED)
    other = Match(2, 7, uuid4(), "https://example/replay", LOSER, PLAYERS, MatchStats(True, (
        replace(DARK_STATS, goals=9, saves=9, score=9999),)), playlist=playlist, played_at=PLAYED)
    return Video(7, Player("Dark", *DARK), (first, other))


class FakeLlm:
    """Answers each question with the next of `answers`, and raises it if it is an error."""

    def __init__(self, *answers: Draft | LlmError):
        self.answers = list(answers)
        self.asked: list[tuple[str, str]] = []
        self.waits: list[float] = []

    def __call__(self, instructions: str, question: str) -> Draft:
        self.asked.append((instructions, question))
        answer = self.answers.pop(0)
        if isinstance(answer, LlmError):
            raise answer
        return answer

    def write(self, of: Video | None = None, chance: float = HOOK_STYLE, used_titles=()):
        return write_text(of or video(), "Dark", STARTS, used_titles, SETTINGS, self, self.waits.append,
                          lambda: chance)


def no_answer() -> FakeLlm:
    return FakeLlm(*[LlmError("Ollama is down")] * (METADATA.llm.retries + 1))


def drafts(*titles: str) -> Draft:
    return Draft(titles=[*titles, *[titles[-1]] * (TITLES - len(titles))], learning=LEARNING)


def test_a_hook_gets_the_name_and_the_ending_and_the_description_the_learning_text_and_the_matches():
    text = FakeLlm(HOOKS).write()

    assert text.title == f"Nadie lee el juego como Dark{ENDING}"
    assert text.description == f"Aprende a rotar como Dark en ranked 2v2. ¡Síguenos y no te pierdas nada!\n\n{MATCHES}"
    assert text.warning is None


def test_a_video_gets_a_fact_title_one_time_in_fact_title_one_in():
    for chance, draft, style in [(FACT_STYLE, FACTS, "Each title says one of the facts below"),
                                 (HOOK_STYLE, HOOKS, "The titles are hooks")]:
        llm = FakeLlm(draft)

        llm.write(chance=chance)

        [(instructions, _)] = llm.asked
        assert style in instructions


def test_a_fact_title_gets_its_facts_filled_in():
    assert FakeLlm(FACTS).write(chance=FACT_STYLE).title == f"Dark se mide contra Zen en ranked 2v2{ENDING}"


def test_the_llm_is_told_the_kind_of_match_and_the_words_false_of_it():
    for playlist, kind in [(RANKED_PLAYLIST, METADATA.ranked), (PRIVATE_PLAYLIST, METADATA.private)]:
        llm = FakeLlm(HOOKS)

        llm.write(video(playlist=playlist))

        [(instructions, _)] = llm.asked
        assert 'the language "es"' in instructions
        assert KINDS[playlist] in instructions
        assert f'it becomes\n  "{kind.mode}"' in instructions
        assert ", ".join(kind.banned_words) in instructions


def test_the_llm_is_told_the_facts_from_the_best_with_examples_of_their_titles():
    llm = FakeLlm(FACTS)

    llm.write(chance=FACT_STYLE)

    [(instructions, question)] = llm.asked
    facts = question.split("The facts of the video, from the best one:\n")[1].split("\n\n")[0].splitlines()
    assert len(facts) == 4
    assert facts[0].startswith("- {rival}, another professional player, plays on the other team")
    assert "{teammate}" in facts[1] and "{goals} goals in one match" in facts[2] and "{matches} matches" in facts[3]
    examples = question.split("Examples of titles, for the style:\n")[1].split("\n\n")[0].splitlines()
    lists = METADATA.titles
    assert {example[2:] for example in examples} <= {*lists.rival, *lists.teammate, *lists.goals, *lists.format}
    assert '"contra"' in instructions and '"una partida"' in instructions


def test_the_llm_is_told_what_the_viewer_can_learn_from_the_player_s_stats():
    llm = FakeLlm(HOOKS)

    llm.write()

    [(instructions, _)] = llm.asked
    assert "finishing, as {name} scored 6 goals in one match" in instructions
    assert "flip resets, as {name} did 1 in one match" in instructions
    assert "defending" not in instructions


def test_the_llm_is_never_told_a_name_nor_the_players_points():
    llm = FakeLlm(FACTS)

    llm.write(chance=FACT_STYLE)

    told = " ".join(llm.asked[0]).replace(",", " ").split()
    assert not {"Dark", "Zen", "Atow", "Mohammed", "734"} & set(told)


def test_the_llm_is_told_the_tone_and_shown_examples_of_that_tone():
    for player, tone, hooks in [(WINNER, "great match", METADATA.titles.hooks),
                                (LOSER, "bad match", METADATA.bad_titles.hooks)]:
        llm = FakeLlm(HOOKS)

        llm.write(video(player))

        [(_, question)] = llm.asked
        assert tone in question
        assert sum(f"- {hook}\n" in question for hook in hooks) == min(8, len(hooks))


def test_a_title_of_the_most_preferred_fact_is_chosen():
    draft = drafts("{name}: {matches} partidas completas de {mode}", "{name} y sus {goals} goles en una partida",
                   "{name} junto a {teammate}, a tope", FACT)

    chosen = {FakeLlm(draft).write(chance=FACT_STYLE).title for _ in range(30)}

    assert chosen == {f"Dark junto a Atow, a tope{ENDING}", f"Dark se mide contra Zen en ranked 2v2{ENDING}"}


def test_a_title_that_fits_phones_with_the_ending_is_preferred():
    long = "Esto que hace {name} en cada partida de {mode} no lo hace nadie más"
    short = "Así juega {name}"

    assert {FakeLlm(drafts(long, short)).write().title for _ in range(20)} == {f"Así juega Dark{ENDING}"}


@pytest.mark.parametrize(("title", "problem"), [
    ("{name} y {rival} en {mode}", "as a title of rival, it doesn't say that {rival} is a rival"),
    ("{name} junto a {teammate} contra todos", "as a title of teammate, it calls {teammate} a rival: contra"),
    ("{name} mete {goals} goles", "as a title of goals, it doesn't say that the stat is of one match"),
    ("Mira cómo juega hoy {name} contra {rival}", "has more than 2 words before {name}"),
    ("{name} hace {saves} salvadas en una partida", "unknown placeholder {saves}"),
    ("{name} mete {goals} goles en una partida, top 1", "has a number"),
    ("{name} sufre una prórroga de {mode}", "it says the match went to overtime (prórroga)"),
])
def test_a_fact_title_says_a_fact_of_the_video_as_its_titles_must(title, problem):
    facts = video_facts(video(), LISTED, METADATA.standout)

    _, found = title_problem(title, facts, METADATA.words)

    assert found.startswith("it says no fact of the video: ") and problem in found


def test_a_fact_title_says_overtime_only_when_the_first_match_went_to_overtime():
    facts = video_facts(video(stats=replace(STATS, overtime=True)), LISTED, METADATA.standout)

    assert title_problem("{name} sufre una prórroga de {mode}", facts, METADATA.words) == (2, None)


@pytest.mark.parametrize(("title", "problem"), [
    ("{name} contra {rival}", "unknown placeholder {rival}"),
    ("{name} mete {goals} goles", "unknown placeholder {goals}"),
    ("Sin nombre", "{name} is missing"),
    ("{name} y {name}", "{name} appears more than once"),
    ("{name} <3", "YouTube refuses < and >"),
    ("{name} en el top 1", "has a number"),
    ("{name} hasta la prórroga", "it says the match went to overtime"),
])
def test_a_hook_is_a_title_of_no_fact(title, problem):
    _, found = title_problem(title, None, METADATA.words)

    assert problem in found


def test_a_hook_may_have_the_name_anywhere():
    assert title_problem("Cómo se juega {mode} de verdad, por {name}", None, METADATA.words) == (0, None)


@pytest.mark.parametrize(("title", "problem"), [
    ("{name} en www.example.com", "it has a link"),
    ("¡{name} GANA otra vez!", "it has banned words: gana"),
    ("El nuevo nivel de {name}", "it has banned words: nuevo"),
    ("{name} sin miedo a nada", "it copies an example, but for one word at most"),
    ("¡{name}, sin miedo a nada!", "it copies an example, but for one word at most"),
    ("{name} sin ningún miedo a nada", "it copies an example, but for one word at most"),
    ("{name} " + "x" * (MAX_TITLE_LENGTH - 3), "it is longer than 100 characters with the names"),
])
def test_refuses_a_hook_that_says_what_it_mustn_t(title, problem, capsys):
    llm = FakeLlm(drafts(title), HOOKS)

    llm.write()

    assert len(llm.asked) == 2
    assert f"Try 1: no title can be used: {title!r}: {problem}" in capsys.readouterr().out


@pytest.mark.parametrize(("title", "banned"), [
    ("{name} rompe el ranked", "ranked"),
    ("{name} en clasificatoria", "clasificatoria"),
    ("{name} llega hasta el final", "final"),
    ("{name} y su mejor scrim", "scrim"),
])
def test_a_private_video_s_title_never_says_what_is_false_of_a_private_lobby(title, banned):
    assert problem_in(title, ("name",), (), [*METADATA.llm.banned_words, *METADATA.private.banned_words]) == (
        f"it has banned words: {banned}")


def test_the_kind_of_match_written_out_counts_as_mode():
    draft = Draft(titles=["{name}: {matches} partidas completas de Ranked 2v2"] * TITLES,
                  learning="Aprende a rotar en ranked 2v2 como {name}. ¡Síguenos!")

    text = FakeLlm(draft).write(chance=FACT_STYLE)

    assert text.title == f"Dark: 2 partidas completas de Ranked 2v2{ENDING}"
    assert text.description.startswith("Aprende a rotar en ranked 2v2 como Dark. ¡Síguenos!\n\nPartidas:")


def test_a_kind_written_out_that_copies_an_example_still_copies_it(capsys):
    llm = FakeLlm(drafts("{name}: {matches} partidas de ranked 2v2 desde su POV"), FACTS)

    llm.write(chance=FACT_STYLE)

    assert "it copies an example, but for one word at most" in capsys.readouterr().out


@pytest.mark.parametrize("playlist", [RANKED_PLAYLIST, PRIVATE_PLAYLIST])
def test_a_video_s_title_may_say_ssl_as_its_players_are(playlist):
    assert FakeLlm(drafts("{name} arriesgando todo en SSL")).write(video(playlist=playlist)).title == (
        f"Dark arriesgando todo en SSL{ENDING}")


def test_a_title_too_similar_to_one_the_player_had_is_never_chosen_while_another_is_left():
    used = [f"Nadie lee el juego como Dark{ENDING}", "Así juega Dark"]
    llm = FakeLlm(drafts("Nadie lee el juego como {name} hoy", "Así juega {name}"), drafts(HOOK, "Mira a {name}"))

    text = llm.write(used_titles=used)

    assert text.title == f"Mira a Dark{ENDING}"
    assert len(llm.asked) == 2


def test_asks_again_at_once_when_the_answer_can_t_be_used():
    llm = FakeLlm(Draft(titles=["Sin nombre"] * TITLES, learning="Hola"), HOOKS)

    assert llm.write().warning is None
    assert len(llm.asked) == 2
    assert llm.waits == []


def test_waits_before_asking_again_when_there_is_no_answer():
    llm = FakeLlm(LlmError("Ollama is down"), HOOKS)

    assert llm.write().warning is None
    assert llm.waits == [RETRY_WAIT_SECONDS]


def settings_description(playlist: str = RANKED_PLAYLIST) -> str:
    mode = METADATA.kinds[playlist].mode
    return f"{fill(METADATA.learning, name='Dark', mode=mode)}\n\n{MATCHES}"


@pytest.mark.parametrize(("player", "hooks"), [(WINNER, METADATA.titles.hooks), (LOSER, METADATA.bad_titles.hooks)])
def test_uses_the_settings_hooks_after_the_last_retry(player, hooks):
    llm = no_answer()

    text = llm.write(video(player))

    assert text.title.removesuffix(ENDING) in {fill(hook, name="Dark") for hook in hooks}
    assert text.description == settings_description()
    assert text.warning == ("The title and description come from settings.toml: the LLM gave nothing usable in 4 "
                            "tries. The last one: Ollama is down")
    assert llm.waits == [RETRY_WAIT_SECONDS] * 3


def test_uses_the_settings_titles_of_the_most_preferred_facts_after_the_last_retry():
    titles = {no_answer().write(video(playlist=PRIVATE_PLAYLIST), FACT_STYLE).title for _ in range(30)}

    lists = METADATA.titles
    assert titles <= {fill(phrase, name="Dark", rival="Zen", teammate="Atow", mode="SSL 2v2") + ENDING
                      for phrase in [*lists.rival, *lists.teammate]}
    assert len(titles) > 1


def test_the_settings_titles_too_similar_to_the_player_s_are_left_for_the_next_facts():
    lists = METADATA.titles
    values = {"name": "Dark", "rival": "Zen", "teammate": "Atow", "mode": "ranked 2v2", "goals": "6", "matches": "2"}
    used = [fill(phrase, **values) for phrase in [*lists.rival, *lists.teammate]]

    text = no_answer().write(chance=FACT_STYLE, used_titles=used)

    assert text.title.removesuffix(ENDING) in {fill(phrase, **values) for phrase in lists.goals}
    assert "used again" not in text.warning


def test_a_settings_title_is_used_again_with_a_warning_once_every_one_is_too_similar():
    used = [fill(hook, name="Dark") for hook in METADATA.titles.hooks]

    text = no_answer().write(used_titles=used)

    assert text.title.removesuffix(ENDING) in used
    assert text.warning.endswith(". Every title of settings.toml is one word or less from one the player had, so one "
                                 "is used again")


@pytest.mark.parametrize("stats", [None, MatchStats(False, STATS.players[1:])])
def test_uses_the_settings_text_without_asking_when_the_player_has_no_stats(stats):
    llm = FakeLlm()

    text = llm.write(video(stats=stats), FACT_STYLE)

    assert text.title.removesuffix(ENDING) in {fill(phrase, name="Dark", mode="ranked 2v2", matches="2")
                                               for phrase in METADATA.titles.format}
    assert text.warning == ("The title and description come from settings.toml: the first match has no stats of "
                            "the player")
    assert llm.asked == []


@pytest.mark.parametrize("playlists", [(None, None), (RANKED_PLAYLIST, PRIVATE_PLAYLIST), ("ranked-standard",) * 2])
def test_a_video_whose_matches_are_not_of_one_known_playlist_fails(playlists):
    first, other = video().matches
    mixed = Video(7, Player("Dark", *DARK), (replace(first, playlist=playlists[0]), replace(other, playlist=playlists[1])))

    with pytest.raises(MetadataFailed, match="The video's matches must all be of one playlist of ranked-doubles, "
                                             "private, not"):
        FakeLlm().write(mixed)


def learning(text: str) -> str:
    return usable_text(text, {"name": "Dark", "mode": "ranked 2v2"}, ["6", "1"], METADATA.learning, BANNED,
                       "learning text", METADATA.words)


def test_the_learning_text_may_say_a_stat_it_was_told_of_one_match():
    assert learning("Aprende a definir como {name}, que metió 6 goles en una partida. ¡Síguenos!") == (
        "Aprende a definir como Dark, que metió 6 goles en una partida. ¡Síguenos!")


@pytest.mark.parametrize(("text", "problem"), [
    ("  ", "it is empty"),
    ("é" * 2501, "longer than YouTube's 5000 bytes"),
    ("Metió 6 goles. ¡Síguenos!", "it has a number without saying it is of one match: 'Metió 6 goles'"),
    ("Hizo 4 salvadas en una partida.", "it has numbers it wasn't told: 4"),
    ("Juega en 2v2 como {name}.", "it has numbers it wasn't told: 2"),
    ("Aprende de {rival}.", "it has a brace that is not part of {name}, {mode}"),
    ("Una victoria más de {name}.", "it has banned words: victoria"),
    ("Un 4-1 de {name} en una partida.", "it has a score: '4-1'"),
    (METADATA.learning, "it copies the example, but for one word at most"),
    (METADATA.learning.replace("\n\n", " ").replace(" 🔔", ""), "it copies the example, but for one word at most"),
    (METADATA.learning.replace("{mode}", "ranked 2v2").replace("mira", "observa"),
     "it copies the example, but for one word at most"),
])
def test_refuses_a_learning_text(text, problem):
    with pytest.raises(Unusable, match="the learning text can't be used") as raised:
        learning(text)

    assert problem in str(raised.value)


def test_refuses_a_learning_text_too_long_for_the_description_with_the_matches(capsys):
    llm = FakeLlm(Draft(titles=[HOOK] * TITLES, learning="é" * 2450), HOOKS)

    llm.write()

    assert len(llm.asked) == 2
    assert ("Try 1: the learning text can't be used: with the matches, the description is longer than YouTube's 5000 "
            "bytes") in capsys.readouterr().out


def test_the_example_settings_show_the_llm_nothing_it_can_t_write():
    for kind in METADATA.kinds.values():
        banned = [*METADATA.llm.banned_words, *kind.banned_words]
        for phrases in (METADATA.titles, METADATA.bad_titles):
            assert [hook for hook in phrases.hooks if title_problem(hook, None, METADATA.words)[1]
                    or problem_in(hook, ("name", "mode"), (), banned)] == []
        assert usable_text(METADATA.learning + " ", {"name": "Dark", "mode": kind.mode}, (), "", banned,
                           "learning text", METADATA.words)
