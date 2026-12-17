from dataclasses import replace
from uuid import uuid4

import pytest

from autohighlights_common.matches import Match, MatchPlayer, MatchStats, PlayerStats, ProPlayer
from autohighlights_common.settings import MAX_TITLE_LENGTH, MetadataJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

from llm import LlmError
from writer import (
    RETRY_WAIT_SECONDS,
    TITLES,
    Draft,
    Unusable,
    describe_stats,
    usable_description,
    usable_titles,
    write_text,
)

SETTINGS = example_settings(MetadataJobSettings)
METADATA = SETTINGS.metadata
WINNER = ProPlayer("Pro", "steam", "1", "blue", on_winning_team=True)
LOSER = replace(WINNER, on_winning_team=False)
PRO_STATS = PlayerStats("steam", "1", "blue", score=734, goals=3, saves=4, shots=6)
STATS = MatchStats(overtime=False, players=(
    PRO_STATS,
    PlayerStats("steam", "2", "blue", score=300),
    PlayerStats("epic", "3", "orange", score=500),
    PlayerStats("epic", "4", "orange", score=200),
))
FACTS = ["mode: 2v2", "goals: 3", "saves: 4"]
EXAMPLE = "Un ejemplo.\n\nDale like."
BANNED = ["gana", "victoria"]
TITLE = "{name} y sus 3 goles en SSL"
DRAFT = Draft(titles=[TITLE] * TITLES, description="{name} vuela por el campo. ¡Dale like y suscríbete!")


def video(player: ProPlayer = WINNER, stats: MatchStats | None = STATS) -> Video:
    """A video whose first match is the one that counts."""
    players = (MatchPlayer("SirRex", "blue", pov=True),)
    first = Match(1, 7, uuid4(), "https://example/replay", player, players, stats)
    other = Match(2, 7, uuid4(), "https://example/replay", LOSER, players, MatchStats(True, (
        replace(PRO_STATS, goals=9, score=9999),)))
    return Video(7, player, (first, other))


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

    def write(self, of: Video):
        return write_text(of, "SirRex", (), SETTINGS, self, self.waits.append)


def test_a_match_the_player_won_gets_the_llm_s_title_with_the_tag():
    text = FakeLlm(DRAFT).write(video(WINNER))

    assert text.title == f"SirRex y sus 3 goles en SSL{METADATA.title_tag}"
    assert text.description == "SirRex vuela por el campo. ¡Dale like y suscríbete!"
    assert text.warning is None


def test_a_match_the_player_did_not_win_gets_the_llm_s_title_without_the_tag():
    assert FakeLlm(DRAFT).write(video(LOSER)).title == "SirRex y sus 3 goles en SSL"


def test_the_llm_is_told_the_tone_the_stats_and_phrases_of_that_tone():
    for player, tone, phrases in [(WINNER, "great match", METADATA.title_phrases),
                                  (LOSER, "bad match", METADATA.bad_title_phrases)]:
        llm = FakeLlm(DRAFT)

        llm.write(video(player))

        (instructions, question), = llm.asked
        assert 'the language "es"' in instructions
        assert tone in question
        assert "- goals: 3" in question and "9" not in question
        assert sum(f"- {phrase}\n" in question for phrase in phrases) == 8


def test_the_llm_is_never_told_a_name_nor_the_players_points():
    llm = FakeLlm(DRAFT)

    llm.write(video())

    told = " ".join(llm.asked[0])
    assert "SirRex" not in told and "Pro" not in told and "734" not in told


def test_asks_again_at_once_when_the_answer_can_t_be_used():
    llm = FakeLlm(Draft(titles=["Sin nombre"] * TITLES, description="Hola"), DRAFT)

    assert llm.write(video()).warning is None
    assert len(llm.asked) == 2
    assert llm.waits == []


def test_waits_before_asking_again_when_there_is_no_answer():
    llm = FakeLlm(LlmError("Ollama is down"), DRAFT)

    assert llm.write(video()).warning is None
    assert llm.waits == [RETRY_WAIT_SECONDS]


@pytest.mark.parametrize(("player", "phrases", "tag"), [
    (WINNER, METADATA.title_phrases, METADATA.title_tag),
    (LOSER, METADATA.bad_title_phrases, ""),
])
def test_uses_the_settings_phrases_after_the_last_retry(player, phrases, tag):
    llm = FakeLlm(*[LlmError("Ollama is down")] * 4)

    text = llm.write(video(player))

    assert text.title in {phrase.replace("{name}", "SirRex") + tag for phrase in phrases}
    assert text.description == METADATA.description
    assert text.warning == ("The title and description come from settings.toml: the LLM gave nothing usable in 4 "
                            "tries. The last one: Ollama is down")
    assert llm.waits == [RETRY_WAIT_SECONDS] * 3


@pytest.mark.parametrize("stats", [None, MatchStats(False, STATS.players[1:])])
def test_uses_the_settings_phrases_without_asking_when_the_player_has_no_stats(stats):
    llm = FakeLlm()

    text = llm.write(video(stats=stats))

    assert text.warning == ("The title and description come from settings.toml: the first match has no stats of "
                            "the player")
    assert llm.asked == []


def test_the_facts_of_a_good_match_leave_out_what_the_player_did_not_do():
    facts = describe_stats(PRO_STATS, replace(STATS, overtime=True), good=True)

    assert facts == ["mode: 2v2", "goals: 3", "saves: 4", "shots: 6", "they had the most points of all the players",
                     "the match went to overtime"]


def test_the_facts_of_a_bad_match_say_what_the_player_did_not_do():
    facts = describe_stats(STATS.players[3], STATS, good=False)

    assert "goals: 0" in facts
    assert facts[-1] == "they had the fewest points of all the players"


def test_takes_only_the_titles_that_can_be_used():
    titles = ["Sin nombre", TITLE, "{name}  no  perdona en 2v2"]

    assert usable_titles(titles, "SirRex", FACTS, (), BANNED) == [TITLE, "{name} no perdona en 2v2"]


@pytest.mark.parametrize(("title", "problem"), [
    ("Un PRO en SSL", "exactly once"),
    ("{name} contra {name}", "exactly once"),
    ("{player} en SSL", "brace"),
    ("{name} <3", "YouTube refuses"),
    ("{name} mete 5 goles", "not in the stats: 5"),
    ("{name} y un 4-3 de locura", "a score: '4-3'"),
    ("{name} y un 4 a 3 de locura", "a score: '4 a 3'"),
    ("{name} en www.example.com", "a link"),
    ("¡{name} GANA en SSL!", "banned words: gana"),
    ("{name} " + "x" * (MAX_TITLE_LENGTH - 6), "longer than 100 characters"),
    ("{name} NO perdona en SSL", "copies an example"),
])
def test_refuses_a_title(title, problem):
    with pytest.raises(Unusable, match="no title can be used") as raised:
        usable_titles([title], "SirRex", FACTS, ["{name} no perdona en SSL"], BANNED)

    assert problem in str(raised.value)


def test_a_banned_word_inside_another_word_is_fine():
    assert usable_titles(["{name} con ganas de más"], "SirRex", FACTS, (), BANNED)


def test_the_description_can_have_the_name_as_often_as_needed_or_not_at_all():
    assert usable_description(" {name}, puro {name}. ", "SirRex", FACTS, EXAMPLE, BANNED) == "SirRex, puro SirRex."
    assert usable_description("Puro nivel.", "SirRex", FACTS, EXAMPLE, BANNED) == "Puro nivel."


@pytest.mark.parametrize(("description", "problem"), [
    ("  ", "empty"),
    ("é" * 2501, "longer than YouTube's 5000 bytes"),
    ("Se llevó la victoria.", "banned words: victoria"),
    ("Metió 9 goles.", "not in the stats: 9"),
    ("Un ejemplo. Dale like.", "copies the example"),
])
def test_refuses_a_description(description, problem):
    with pytest.raises(Unusable, match=problem):
        usable_description(description, "SirRex", FACTS, EXAMPLE, BANNED)


def test_the_example_settings_show_the_llm_nothing_it_can_t_write():
    phrases = [*METADATA.title_phrases, *METADATA.bad_title_phrases]

    assert usable_titles(phrases, "SirRex", FACTS, (), METADATA.llm.banned_words) == phrases
    assert usable_description(METADATA.description, "SirRex", FACTS, EXAMPLE, METADATA.llm.banned_words)
