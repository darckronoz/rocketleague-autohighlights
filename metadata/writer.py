"""The video's YouTube title and description, which an LLM writes from the player's stats in the video's first match,
their best one: positive if they won it, and lightly teasing otherwise. What it writes is checked before it is used.
When it writes nothing usable, they come from the settings instead."""

import random
import re
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, Field

from autohighlights_common.jobs import counted
from autohighlights_common.matches import MatchStats, PlayerStats
from autohighlights_common.settings import (
    MAX_DESCRIPTION_BYTES,
    MAX_TITLE_LENGTH,
    MetadataJobSettings,
    banned_words_in,
)
from autohighlights_common.videos import Video

from llm import LlmError
from phrases import choose_title

# How many titles the LLM writes at once, to choose from those that can be used.
TITLES = 5
# How many of the settings' phrases show it the style, chosen at random so the titles vary.
EXAMPLES = 8
# The wait before asking again when the LLM gave no answer.
RETRY_WAIT_SECONDS = 5

NAME = "{name}"
NUMBER = re.compile(r"\d+")
# Two numbers as a score is written: 4-0, 4:0 or "4 a 0". Not 2v2.
SCORE = re.compile(r"\d\s*(?:[-–—:]|\ba\b)\s*\d")
LINK = re.compile(r"https?:|www\.", re.IGNORECASE)

INSTRUCTIONS = """\
You write the title and the description of YouTube videos for a Rocket League channel, in the language "{language}".
Each video has several whole ranked matches in SSL, the highest rank, one after the other, from the point of view of a
professional player. The title and the description are about the first match, their best one of the video.

Rules:
- Write everything in the language "{language}", as its Rocket League players talk, with correct spelling and accents.
  Translate the names of the stats too, except "flip reset".
- Write {name} where the player's name goes, exactly like that, with the braces. You don't know their name.
- You are the channel, not the player: talk about {name} in the third person.
- Each title has {name} exactly once and at most 60 characters, and no hashtags or emojis.
- For each of the {titles} titles, take a different example and write a new title with the same idea and the same
  tone, in other words. One of them can use a stat. Never copy an example.
- The description is plain text: 2 short sentences about how {name} played in the first match, with the tone of the
  titles and at most 2 stats, then one that asks viewers to like the video and subscribe to the channel, in your own
  words. Say that it was in the first match of the video, as the stats are not those of the whole video.
- Only use numbers from the stats, for the stat they belong to. Don't invent plays, records or rivals.
- Never say who won or lost, or the score of the match.
- No links, no < and no >."""

GOOD_TONE = "{name} had a great match. Be positive and exciting: show how good they are."
BAD_TONE = """\
{name} had a bad match. Be funny: tease them with irony, as a friend would, about how they played this match. The joke
is that even a professional has matches like this one, so every title says that it went badly. Don't praise or console
them. No insults, and nothing about them as a person or about their career."""


class Draft(BaseModel):
    """What the LLM writes for a video, with {name} in place of the player's name."""

    titles: Annotated[list[str], Field(min_length=TITLES, max_length=TITLES)]
    description: str


# Asks the LLM with the instructions and the question. Raises LlmError if it gives no answer.
AskLlm = Callable[[str, str], Draft]


@dataclass(frozen=True)
class VideoText:
    title: str
    description: str
    # Why they come from the settings, when the LLM wrote nothing usable.
    warning: str | None = None


class Unusable(Exception):
    """What the LLM wrote can't be used. The message says why."""


class NothingUsable(Exception):
    """The LLM gave nothing usable in any of its tries. The message says why, with the last try's problem."""


def ask_until_usable[Text](attempt: Callable[[], Text], retries: int,
                           sleep: Callable[[float], None] = time.sleep) -> Text:
    """What `attempt`, which asks the LLM and checks its answer, gives. It is tried again, up to `retries` times, while
    it raises LlmError or Unusable, after a wait when the LLM gave no answer. Raises NothingUsable after the last
    try."""
    for number in range(1, retries + 2):
        try:
            return attempt()
        except (LlmError, Unusable) as error:
            print(f"Try {number}: {error}")
            problem = f"the LLM gave nothing usable in {counted(number, 'try', 'tries')}. The last one: {error}"
            if isinstance(error, LlmError) and number <= retries:
                sleep(RETRY_WAIT_SECONDS)
    raise NothingUsable(problem)


def write_text(video: Video, name: str, used_titles: Collection[str], settings: MetadataJobSettings, ask: AskLlm,
               sleep: Callable[[float], None] = time.sleep) -> VideoText:
    """The title and description of the video, from its first match, whose POV player shows as `name`. The LLM is asked
    again, up to the settings' `retries`, while it gives nothing usable."""
    metadata = settings.metadata
    match = video.matches[0]
    good = match.won
    phrases = metadata.title_phrases if good else metadata.bad_title_phrases
    tag = metadata.title_tag if good else ""

    if match.player_stats is None:
        problem = "the first match has no stats of the player"
    else:
        facts = describe_stats(match.player_stats, match.stats, good)
        instructions = INSTRUCTIONS.replace("{language}", settings.channel.language).replace("{titles}", str(TITLES))

        def attempt() -> VideoText:
            draft = ask(instructions, question(facts, good, phrases, metadata.description))
            titles = usable_titles(draft.titles, name, facts, phrases, metadata.llm.banned_words)
            description = usable_description(draft.description, name, facts, metadata.description,
                                             metadata.llm.banned_words)
            return VideoText(choose_title(name, used_titles, titles, tag), description)

        try:
            return ask_until_usable(attempt, metadata.llm.retries, sleep)
        except NothingUsable as error:
            problem = str(error)
    return VideoText(choose_title(name, used_titles, phrases, tag), metadata.description,
                     f"The title and description come from settings.toml: {problem}")


def describe_stats(player: PlayerStats, match: MatchStats, good: bool) -> list[str]:
    """What the LLM is told about the match, one fact per line: what the player did, and neither the score nor who won.
    After a good match, what they didn't do is left out. The epic saves are always left out: told about both, the LLM
    mixes them up with the saves."""
    counts = {
        "goals": player.goals,
        "assists": player.assists,
        "saves": player.saves,
        "shots": player.shots,
        "flip resets": player.flip_resets,
        "opponents' cars demolished": player.demos_inflicted,
        "times their own car was demolished": player.demos_taken,
    }
    team_size = len(match.players) // 2
    facts = [f"mode: {team_size}v{team_size}"]
    facts += [f"{what}: {count}" for what, count in counts.items() if count or not good]
    scores = [other.score for other in match.players]
    if player.score == max(scores):
        facts.append("they had the most points of all the players")
    elif player.score == min(scores) and not good:
        facts.append("they had the fewest points of all the players")
    if match.overtime:
        facts.append("the match went to overtime")
    return facts


def question(facts: Sequence[str], good: bool, phrases: Sequence[str], description: str) -> str:
    examples = random.sample(phrases, min(EXAMPLES, len(phrases)))
    return "\n".join([
        GOOD_TONE if good else BAD_TONE,
        "\nThe player's stats in the first match:", *(f"- {fact}" for fact in facts),
        "\nExamples of titles, for the style:", *(f"- {example}" for example in examples),
        "\nAn example of a description, for the style:", description,
    ])


def usable_titles(titles: Sequence[str], name: str, facts: Sequence[str], phrases: Collection[str],
                  banned_words: Collection[str]) -> list[str]:
    """The titles that can be used, still with {name}. Raises Unusable, with what is wrong with each, if none can."""
    usable, problems = [], []
    copied = {phrase.casefold() for phrase in phrases}
    for title in (" ".join(title.split()) for title in titles):
        problem = problem_in(title, facts, banned_words)
        if problem is None and title.count(NAME) != 1:
            problem = f"it doesn't have {NAME} exactly once"
        if problem is None and len(title.replace(NAME, name)) > MAX_TITLE_LENGTH:
            problem = f"it is longer than {MAX_TITLE_LENGTH} characters with the player's name"
        if problem is None and title.casefold() in copied:
            problem = "it copies an example"
        if problem is None:
            usable.append(title)
        else:
            problems.append(f"{title!r}: {problem}")
    if not usable:
        raise Unusable(f"no title can be used: {'; '.join(problems)}")
    return usable


def usable_description(description: str, name: str, facts: Sequence[str], example: str,
                       banned_words: Collection[str], what: str = "description") -> str:
    """The description, or the text that is `what`, with the player's name. Raises Unusable if it can't be used."""
    filled = description.strip().replace(NAME, name)
    problem = problem_in(description, facts, banned_words)
    if problem is None and not filled:
        problem = "it is empty"
    if problem is None and len(filled.encode()) > MAX_DESCRIPTION_BYTES:
        problem = f"it is longer than YouTube's {MAX_DESCRIPTION_BYTES} bytes"
    if problem is None and description.split() == example.split():
        problem = "it copies the example"
    if problem is not None:
        raise Unusable(f"the {what} can't be used: {problem}")
    return filled


def problem_in(text: str, facts: Sequence[str], banned_words: Collection[str]) -> str | None:
    """What a title or description of the LLM has that it was told not to write, or None if it has nothing of it."""
    if set("{}") & set(text.replace(NAME, "")):
        return f"it has a brace that is not part of {NAME}"
    if set("<>") & set(text):
        return "it has < or >, which YouTube refuses"
    if LINK.search(text):
        return "it has a link"
    if score := SCORE.search(text):
        return f"it has a score: {score.group()!r}"
    if unknown := set(NUMBER.findall(text)) - set(NUMBER.findall(" ".join(facts))):
        return f"it has numbers that are not in the stats: {', '.join(sorted(unknown))}"
    if banned := banned_words_in(text, banned_words):
        return f"it has banned words: {', '.join(banned)}"
    return None
