"""A short's text for YouTube Shorts, Instagram Reels and TikTok: a title and a caption, which an LLM writes from who
scored, how many goals the short has and from how many matches, as hooks for a viral clip. What it writes is checked
before it is used. When it writes nothing usable, they come from the settings instead.

The title shows the player's name, or the settings' stand-in for a name too long for a title. The caption always shows
the name. Each platform gets the title and the caption with its own hashtags from the settings, within its limits.
"""

import random
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, Field

from autohighlights_common.settings import (
    MAX_CAPTION_LENGTH,
    MAX_DESCRIPTION_BYTES,
    MetadataJobSettings,
    ShortsMetadataSettings,
    fill,
    short_caption,
    short_description,
    utf16_length,
)

from errors import MetadataFailed
from phrases import choose_title, clean_name
from writer import EXAMPLES, NAME, TITLES, NothingUsable, Unusable, ask_until_usable, usable_description, usable_titles

INSTRUCTIONS = """\
You write the text of vertical short videos for a Rocket League channel, for YouTube Shorts, Instagram Reels and
TikTok, in the language "{language}". Each short shows goals that a professional player scored in ranked matches of
SSL, the highest rank, from their point of view, one after the other.

Rules:
- Write everything in the language "{language}", as its Rocket League players talk, with correct spelling and accents.
- Write {name} where the player's name goes, exactly like that, with the braces. You don't know their name, and it may
  become "{stand_in}", so each sentence must read well with a name or with "{stand_in}".
- You are the channel, not the player: talk about {name} in the third person.
- The titles are hooks that make people stop scrolling: bold, surprising, a bit provocative, with the energy of a viral
  clip. Taking a risk is good; being mean is not.
- Each title has {name} exactly once, at most 60 characters, and no hashtags or emojis. Write {titles} titles, each
  with a different idea, in the style of the examples and in your own words. Never copy an example.
- The caption is plain text: 1 or 2 short, punchy sentences about the goals, then one that asks viewers to follow the
  channel for more, in your own words. It can use {name} and a few emojis.
- Say only what you are told: who scored, how many goals and from how many matches, with only those numbers. Never
  name a move, a trick or a moment you weren't told about, such as a double tap, a ceiling shot, an overtime goal, an
  assist or a flip reset. Never say who won, the score, records or rivals.
- No insults, and nothing about anyone as a person.
- No hashtags, no links, no < and no >."""


class ShortDraft(BaseModel):
    """What the LLM writes for a short, with {name} in place of the player's name."""

    titles: Annotated[list[str], Field(min_length=TITLES, max_length=TITLES)]
    caption: str


# Asks the LLM with the instructions and the question. Raises LlmError if it gives no answer.
AskShortLlm = Callable[[str, str], ShortDraft]


@dataclass(frozen=True)
class ShortFacts:
    """What a short's text may say: the player's name, as `short_name` cleans it, how many goals the short has, all
    theirs, and from how many matches."""

    name: str
    goals: int
    matches: int


@dataclass(frozen=True)
class ShortText:
    """A short's text on each platform."""

    title: str
    youtube_description: str
    instagram_caption: str
    tiktok_caption: str
    # Why it comes from the settings, when the LLM wrote nothing usable.
    warning: str | None = None


def short_name(name: str) -> str:
    """The player's name as a short's text shows it: as a title does, and without #, so it never adds a hashtag."""
    return clean_name(name.replace("#", " "))


def write_short_text(facts: ShortFacts, used_titles: Collection[str], settings: MetadataJobSettings, ask: AskShortLlm,
                     sleep: Callable[[float], None] = time.sleep) -> ShortText:
    """The text of a short with `facts`, with a title that isn't one of `used_titles` while one is left. The LLM is
    asked again, up to the settings' `retries`, while it gives nothing usable. Raises MetadataFailed if the settings'
    text doesn't fit either."""
    shorts, llm = settings.metadata.shorts, settings.metadata.llm
    phrases = phrases_for(facts, shorts)
    title_name = facts.name if len(facts.name) <= shorts.max_name_length else shorts.name_stand_in
    told = [f"goals by {NAME} in the short: {facts.goals}", f"matches the goals come from: {facts.matches}"]
    instructions = fill(INSTRUCTIONS, language=settings.channel.language, titles=TITLES, stand_in=shorts.name_stand_in)

    def attempt() -> ShortText:
        draft = ask(instructions, question(told, phrases, shorts.caption))
        if hashtagged := [text for text in (*draft.titles, draft.caption) if "#" in text]:
            raise Unusable(f"it has hashtags, which only the settings give: {hashtagged[0]!r}")
        titles = usable_titles(draft.titles, title_name, told, phrases, llm.banned_words)
        caption = usable_description(draft.caption, facts.name, told, shorts.caption, llm.banned_words, "caption")
        return platform_texts(choose_short_title(title_name, used_titles, titles, shorts), caption, shorts)

    try:
        return ask_until_usable(attempt, llm.retries, sleep)
    except NothingUsable as error:
        problem = str(error)
    filled = [fill(phrase, goals=facts.goals, matches=facts.matches) for phrase in phrases]
    title = choose_short_title(title_name, used_titles, filled, shorts)
    try:
        text = platform_texts(title, fill(shorts.caption, name=facts.name), shorts)
    except Unusable as error:
        raise MetadataFailed(f"The LLM gave nothing usable, and the text of settings.toml doesn't fit: "
                             f"{error}") from None
    return ShortText(text.title, text.youtube_description, text.instagram_caption, text.tiktok_caption,
                     f"The title and caption come from settings.toml: {problem}")


def phrases_for(facts: ShortFacts, shorts: ShortsMetadataSettings) -> list[str]:
    """The settings' titles for a short like this one: of one goal, of several goals in one match, or of goals from
    several matches."""
    if facts.goals == 1:
        return shorts.one_goal_phrases
    return shorts.one_match_phrases if facts.matches == 1 else shorts.several_matches_phrases


def question(told: Sequence[str], phrases: Sequence[str], caption: str) -> str:
    examples = random.sample(phrases, min(EXAMPLES, len(phrases)))
    return "\n".join([
        "What the short shows:", *(f"- {fact}" for fact in told),
        "\nExamples of titles, for the style:", *(f"- {example}" for example in examples),
        "\nAn example of a caption, for the style:", caption,
    ])


def choose_short_title(name: str, used_titles: Collection[str], phrases: Sequence[str],
                       shorts: ShortsMetadataSettings) -> str:
    """One of `phrases`, with {name} filled in with `name`, one the shorts haven't had if one is left. The stand-in
    starts a title with a capital, as in "Un PRO...": a name keeps its own spelling."""
    if name == shorts.name_stand_in:
        capital = name[:1].upper() + name[1:]
        phrases = [capital + phrase.removeprefix(NAME) if phrase.startswith(NAME) else phrase for phrase in phrases]
    return choose_title(name, used_titles, phrases, "")


def platform_texts(title: str, caption: str, shorts: ShortsMetadataSettings) -> ShortText:
    """Each platform's text, from the title, the caption and the platform's hashtags. Raises Unusable if one is past
    its platform's limit."""
    text = ShortText(title, short_description(caption, shorts.youtube_hashtags),
                     short_caption(title, caption, shorts.instagram_hashtags),
                     short_caption(title, caption, shorts.tiktok_hashtags))
    problems = [f"the {platform} caption is longer than {MAX_CAPTION_LENGTH} characters"
                for platform, caption in (("Instagram", text.instagram_caption), ("TikTok", text.tiktok_caption))
                if utf16_length(caption) > MAX_CAPTION_LENGTH]
    if len(text.youtube_description.encode()) > MAX_DESCRIPTION_BYTES:
        problems.append(f"the YouTube description is longer than {MAX_DESCRIPTION_BYTES} bytes")
    if problems:
        raise Unusable("; ".join(problems))
    return text
