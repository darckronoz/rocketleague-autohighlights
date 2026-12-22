"""The video's YouTube title and description, which an LLM writes from what is true of the video, in the style of the
settings' texts. What it writes is checked before it is used. When it writes nothing usable, they come from the
settings instead.

The title says a fact of the video (see facts.py) 1 time in the settings' fact_title_one_in, at random, and is a hook,
which grabs attention without one, the other times: positive if the player won their first match, their best one, and
lightly teasing otherwise. A title one word or less from one the player had is only used again when no other is left.
The description is a text for the viewer, of what they can learn from the player, with the call to follow the channel,
then the video's matches (see match_list.py). Nothing says what is false of the video's kind of match."""

import random
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, Field

from autohighlights_common.jobs import counted
from autohighlights_common.matches import PRIVATE_PLAYLIST, RANKED_PLAYLIST, PlayerStats
from autohighlights_common.settings import (
    MAX_DESCRIPTION_BYTES,
    MAX_TITLE_LENGTH,
    PLACEHOLDER,
    FactWords,
    KindSettings,
    MetadataJobSettings,
    MetadataSettings,
    StandoutStats,
    TitlePhrases,
    check_title,
    fill,
    paragraphs,
    words_in,
)
from autohighlights_common.videos import Video

from errors import MetadataFailed
from facts import Fact, video_facts
from llm import LlmError
from match_list import match_list
from phrases import new_titles, too_similar, with_ending

# How many titles the LLM writes at once, to choose from those that can be used.
TITLES = 5
# How many of the settings' titles show it the style, chosen at random so the titles vary.
EXAMPLES = 8
# The wait before asking again when the LLM gave no answer.
RETRY_WAIT_SECONDS = 5

NAME = "{name}"
NUMBER = re.compile(r"\d+")
# Two numbers as a score is written: 4-0, 4:0 or "4 a 0". Not 2v2.
SCORE = re.compile(r"\d\s*(?:[-–—:]|\ba\b)\s*\d")
LINK = re.compile(r"https?:|www\.", re.IGNORECASE)
SENTENCE = re.compile(r"[^.!?\n]+")

# What the LLM is told of each playlist's matches.
KINDS = {
    RANKED_PLAYLIST: "The matches are ranked 2v2 matches in SSL, the highest rank.",
    PRIVATE_PLAYLIST: "The matches are 2v2 matches of SSL players, the highest rank, in a private lobby: they weren't "
                      "ranked, so never say they were. Nothing says whether they were of a tournament, a scrim or "
                      "anything else, so never say what they were.",
}
# How the LLM names the kind of match, for the texts of videos and of shorts.
MODE_RULE = """\
- Write {mode} where you name the kind of match with its format, exactly like that, with the braces: it becomes
  "{mode_text}"."""

INSTRUCTIONS = """\
You write the title and the description of YouTube videos for a Rocket League channel, in the language "{language}".
Each video has several whole matches, one after the other, from the point of view of a professional player. {kind}

Rules:
- Write everything in the language "{language}", as its Rocket League players talk, with correct spelling and accents.
  Translate the names of the stats too, except "flip reset".
- Write {name} where the player's name goes, exactly like that, with the braces. You don't know their name.
{mode_rule}
- You are the channel, not the player: talk about {name} in the third person.
- Each title has {name} exactly once and at most 60 characters, and no hashtags, emojis or digits.
{style}
- The learning text is plain text for the viewer: 1 or 2 short sentences on what they can learn by watching {name},
  such as {skills}. Then one that asks them to follow the channel so they don't miss a video, in the style of the
  example and in your own words. A number in it is always said to be of one match.
- Only say what you are told. Never invent plays, records or players.
- Never say who won or lost, or the score, nor that the matches are new or recent: they may be old.
- Never write these words, which would be false here: {banned}.
- No links, no < and no >."""

HOOK_STYLE = """\
- The titles are hooks that grab attention at once: bold and curious, with hype, so that people have to watch. They
  say no fact of the video: no stats and no other players. {name} can go anywhere. For each of the {titles} titles,
  take a different example and write a new title with the same idea and the same tone, in other words. Never copy an
  example."""

FACT_STYLE = """\
- Each title says one of the facts below, the first ones if it can, with {name} first or at most 2 words in, and grabs
  attention. Write the facts' placeholders, such as {rival} or {goals}, exactly like that, with the braces: you don't
  know the names, and numbers are always placeholders. Say that a player is a rival with words such as {rival_words},
  and a teammate with words such as {teammate_words}. A stat is of one match, not of the whole video: say so with
  words such as {one_match_words}. Only a title of overtime says {overtime_words}. Write in the style of the
  examples, in other words. Never copy an example."""

GOOD_TONE = "{name} had a great match. Be positive and exciting: show how good they are."
BAD_TONE = """\
{name} had a bad match. Be funny: tease them with irony, as a friend would, about how they played this match. The joke
is that even a professional has matches like this one, so every title says that it went badly. Don't praise or console
them. No insults, and nothing about them as a person or about their career."""

# What the LLM is told of each fact a title can say.
TOLD = {
    "rival": "{rival}, another professional player, plays on the other team: a rival of {name}.",
    "teammate": "{teammate}, another professional player, plays on the team of {name}: their teammate.",
    "goals": "{name} scored {goals} goals in one match, the first one of the video: a lot.",
    "saves": "{name} made {saves} saves in one match, the first one of the video: a lot.",
    "flip_resets": "{name} did {flip_resets} flip resets in one match, the first one of the video: a lot.",
    "overtime": "The first match of the video went to overtime.",
    "format": "The video has {matches} matches of {mode}.",
}
# What a viewer can learn from any professional, and what from a stat of the player's in the first match.
GENERAL_SKILLS = "positioning, rotations, decision making, speed and the mechanics of a professional"
STAT_SKILLS = {
    "goals": "finishing, as {name} scored {count} goals in one match",
    "saves": "defending, as {name} made {count} saves in one match",
    "flip_resets": "flip resets, as {name} did {count} in one match",
}


class Draft(BaseModel):
    """What the LLM writes for a video, with {name} in place of the player's name."""

    titles: Annotated[list[str], Field(min_length=TITLES, max_length=TITLES)]
    learning: str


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


def video_kind(video: Video, settings: MetadataSettings) -> tuple[str, KindSettings]:
    """The playlist of the video's matches, with what is true of its matches. Raises MetadataFailed if they aren't all
    of one playlist of the settings."""
    playlists = {match.playlist for match in video.matches}
    if len(playlists) != 1 or (playlist := next(iter(playlists))) not in settings.kinds:
        raise MetadataFailed(f"The video's matches must all be of one playlist of {', '.join(settings.kinds)}, not "
                             f"{', '.join(sorted(map(str, playlists)))}.")
    return playlist, settings.kinds[playlist]


def write_text(video: Video, name: str, starts: Sequence[float], used_titles: Collection[str],
               settings: MetadataJobSettings, ask: AskLlm, sleep: Callable[[float], None] = time.sleep,
               chance: Callable[[], float] = random.random) -> VideoText:
    """The title and description of the video, whose POV player shows as `name`, and whose matches start `starts`
    seconds in. The LLM is asked again, up to the settings' `retries`, while it gives nothing usable. Raises
    MetadataFailed if the video's matches aren't of one known playlist, or the settings' text doesn't fit."""
    metadata = settings.metadata
    playlist, kind = video_kind(video, metadata)
    match = video.matches[0]
    phrases = metadata.titles if match.won else metadata.bad_titles
    facts = (video_facts(video, settings.scraper.listed_names, metadata.standout)
             if chance() < 1 / metadata.fact_title_one_in else None)
    values = {"name": name, "mode": kind.mode, "matches": str(len(video.matches))}
    values |= {placeholder: value for fact in facts or () for placeholder, value in fact.values.items()}
    matches = match_list(video, starts, settings.scraper.listed_names, metadata)
    banned_words = [*metadata.llm.banned_words, *kind.banned_words]

    if match.player_stats is None:
        problem = "the first match has no stats of the player"
    else:
        skills = proven_skills(match.player_stats, metadata.standout)
        instructions = fill(INSTRUCTIONS, language=settings.channel.language, kind=KINDS[playlist],
                            mode_rule=fill(MODE_RULE, mode_text=kind.mode), style=style(facts, metadata.words),
                            skills="; ".join([GENERAL_SKILLS, *(fill(STAT_SKILLS[stat], count=count)
                                                                for stat, count in skills.items())]),
                            banned=", ".join(kind.banned_words))

        def attempt() -> VideoText:
            draft = ask(instructions, question(match.won, facts, phrases, metadata.learning))
            title = usable_title(draft.titles, facts, values, used_titles, phrases, metadata, banned_words)
            learning = usable_text(draft.learning, {"name": name, "mode": kind.mode}, list(map(str, skills.values())),
                                   metadata.learning, banned_words, "learning text", metadata.words)
            description = paragraphs(learning, matches)
            if len(description.encode()) > MAX_DESCRIPTION_BYTES:
                raise Unusable(f"the learning text can't be used: with the matches, the description is longer than "
                               f"YouTube's {MAX_DESCRIPTION_BYTES} bytes")
            return VideoText(title, description)

        try:
            return ask_until_usable(attempt, metadata.llm.retries, sleep)
        except NothingUsable as error:
            problem = str(error)

    title, reused = settings_title(phrases, facts, values, used_titles, metadata.title_ending)
    description = paragraphs(fill(metadata.learning, name=name, mode=kind.mode), matches)
    if len(description.encode()) > MAX_DESCRIPTION_BYTES:
        raise MetadataFailed(f"The LLM gave nothing usable, and the learning text of settings.toml, with the matches, "
                             f"is longer than YouTube's {MAX_DESCRIPTION_BYTES} bytes.")
    warning = f"The title and description come from settings.toml: {problem}"
    if reused:
        warning += ". Every title of settings.toml is one word or less from one the player had, so one is used again"
    return VideoText(title, description, warning)


def proven_skills(stats: PlayerStats, standout: StandoutStats) -> dict[str, int]:
    """The player's stats in the first match that prove a skill, with their counts: goals and saves from their
    standout, and flip resets from one."""
    least = {"goals": standout.goals, "saves": standout.saves, "flip_resets": 1}
    return {stat: getattr(stats, stat) for stat, minimum in least.items() if getattr(stats, stat) >= minimum}


def style(facts: Sequence[Fact] | None, words: FactWords) -> str:
    """The rule of the titles: hooks, or titles that say the facts, with how the settings say them."""
    if facts is None:
        return fill(HOOK_STYLE, titles=TITLES)
    quoted = {f"{name}_words": ", ".join(f'"{word}"' for word in getattr(words, name))
              for name in ("rival", "teammate", "one_match", "overtime")}
    return fill(FACT_STYLE, **quoted)


def question(good: bool, facts: Sequence[Fact] | None, phrases: TitlePhrases, learning: str) -> str:
    """The question for a video of `facts`, or of hooks without them, with examples of the settings' titles."""
    pool = phrases.hooks if facts is None else [phrase for fact in facts for phrase in getattr(phrases, fact.kind)]
    examples = random.sample(pool, min(EXAMPLES, len(pool)))
    told = [] if facts is None else ["\nThe facts of the video, from the best one:",
                                     *(f"- {TOLD[fact.kind]}" for fact in facts)]
    return "\n".join([
        GOOD_TONE if good else BAD_TONE, *told,
        "\nExamples of titles, for the style:", *(f"- {example}" for example in examples),
        "\nAn example of a learning text, for the style:", learning,
    ])


def usable_title(titles: Sequence[str], facts: Sequence[Fact] | None, values: Mapping[str, str],
                 used_titles: Collection[str], phrases: TitlePhrases, settings: MetadataSettings,
                 banned_words: Collection[str]) -> str:
    """The title, of `titles` that can be used, with `values` and the settings' ending, that is too similar to none of
    `used_titles`: of the most preferred facts, then of the length phones show. Raises Unusable, with what is wrong
    with each, if there is none."""
    usable: list[tuple[int, str]] = []
    problems = []
    for title in (" ".join(title.split()) for title in titles):
        checked = mode_as_placeholder(title, values["mode"])
        tier, problem = title_problem(checked, facts, settings.words)
        filled = fill(title, **values)
        if problem is None:
            problem = problem_in(PLACEHOLDER.sub(" ", checked), (), (), banned_words)
        if problem is None and len(filled) > MAX_TITLE_LENGTH:
            problem = f"it is longer than {MAX_TITLE_LENGTH} characters with the names"
        if problem is None and copies(checked, phrases.phrases):
            problem = "it copies an example, but for one word at most"
        if problem is None:
            usable.append((tier, filled))
        else:
            problems.append(f"{title!r}: {problem}")
    if not usable:
        raise Unusable(f"no title can be used: {'; '.join(problems)}")
    new = set(new_titles([title for _, title in usable], used_titles, settings.title_ending))
    if not new:
        raise Unusable(f"every title is one word or less from one the player had: "
                       f"{', '.join(repr(title) for _, title in usable)}")
    best = min(tier for tier, title in usable if title in new)
    return with_ending([title for tier, title in usable if tier == best and title in new], settings.title_ending)


def title_problem(title: str, facts: Sequence[Fact] | None, words: FactWords) -> tuple[int, str | None]:
    """The tier of the fact `title` says, the first of `facts` it says as their titles must, or 0 for a hook when
    `facts` is None, with what is wrong with it, if it says none."""
    problems = []
    for fact in [Fact("hooks")] if facts is None else facts:
        try:
            check_title(title, fact.kind)
        except ValueError as error:
            problem = str(error)
        else:
            problem = words.problem(fact.kind, title)
        if problem is None:
            return (0 if facts is None else fact.tier), None
        problems.append(problem if facts is None else f"as a title of {fact.kind}, {problem}")
    return 0, problems[0] if facts is None else f"it says no fact of the video: {'; '.join(problems)}"


def settings_title(phrases: TitlePhrases, facts: Sequence[Fact] | None, values: Mapping[str, str],
                   used_titles: Collection[str], ending: str) -> tuple[str, bool]:
    """A title of the settings, with `values` and `ending`: a hook, or a title of the most preferred of `facts` that
    has one too similar to none of `used_titles`, and whether every title was. Raises MetadataFailed if the name fits
    no title."""
    if facts is None:
        tiers = [phrases.hooks]
    else:
        tiers = [[phrase for fact in facts if fact.tier == tier for phrase in getattr(phrases, fact.kind)]
                 for tier in sorted({fact.tier for fact in facts})]
    filled = [[title for title in (fill(phrase, **values) for phrase in tier) if len(title) <= MAX_TITLE_LENGTH]
              for tier in tiers]
    if not any(filled):
        raise MetadataFailed(f"The POV player's name {values['name']!r} is too long for any title.")
    for titles in filled:
        if new := new_titles(titles, used_titles, ending):
            return with_ending(new, ending), False
    return with_ending(next(titles for titles in filled if titles), ending), True


def usable_text(text: str, values: Mapping[str, str], numbers: Collection[str], example: str,
                banned_words: Collection[str], what: str, words: FactWords | None = None) -> str:
    """`text`, which is `what`, with `values` filled in. With `words`, a sentence with a number says it is of one match.
    Raises Unusable if it can't be used."""
    filled = fill(text.strip(), **values)
    text = mode_as_placeholder(text, values["mode"])
    problem = problem_in(text, values, numbers, banned_words)
    if problem is None and not filled:
        problem = "it is empty"
    if problem is None and len(filled.encode()) > MAX_DESCRIPTION_BYTES:
        problem = f"it is longer than YouTube's {MAX_DESCRIPTION_BYTES} bytes"
    if problem is None and copies(text, [example]):
        problem = "it copies the example, but for one word at most"
    if problem is None and words is not None and (unsaid := [
            sentence.strip() for sentence in SENTENCE.findall(PLACEHOLDER.sub(" ", text))
            if NUMBER.search(sentence) and not words_in(sentence, words.one_match)]):
        problem = f"it has a number without saying it is of one match: {unsaid[0]!r}"
    if problem is not None:
        raise Unusable(f"the {what} can't be used: {problem}")
    return filled


def copies(text: str, examples: Iterable[str]) -> bool:
    """Whether `text` is one of `examples` but for one word at most, as `too_similar` tells."""
    return any(too_similar(text, example) for example in examples)


def mode_as_placeholder(text: str, mode: str) -> str:
    """`text` with the kind of match written out, as `mode` says it, as {mode}: it is checked as {mode} is."""
    return re.sub(re.escape(mode), "{mode}", text, flags=re.IGNORECASE)


def problem_in(text: str, placeholders: Collection[str], numbers: Collection[str],
               banned_words: Collection[str]) -> str | None:
    """What a text of the LLM has that it was told not to write, or None if it has nothing of it: braces but around
    `placeholders`, numbers but `numbers`, and `banned_words`."""
    bare = text
    for placeholder in placeholders:
        bare = bare.replace(f"{{{placeholder}}}", " ")
    if set("{}") & set(bare):
        allowed = ", ".join(f"{{{placeholder}}}" for placeholder in placeholders) or "a placeholder"
        return f"it has a brace that is not part of {allowed}"
    if set("<>") & set(bare):
        return "it has < or >, which YouTube refuses"
    if LINK.search(bare):
        return "it has a link"
    if score := SCORE.search(bare):
        return f"it has a score: {score.group()!r}"
    if unknown := set(NUMBER.findall(bare)) - set(numbers):
        return f"it has numbers it wasn't told: {', '.join(sorted(unknown))}"
    if banned := words_in(bare, banned_words):
        return f"it has banned words: {', '.join(banned)}"
    return None
