"""A short's text for YouTube Shorts, Instagram Reels and TikTok: a title and a caption, which an LLM writes from who
scored and how many goals the short has, all from one match: the titles as hooks for a viral clip, and the caption as a
short text on what the viewer can learn from the goals, with the call to follow the channel. What it writes is checked
before it is used. When it writes nothing usable, they come from the settings instead. Nothing says what is false of
the match's kind.

The title shows the player's name, or the settings' stand-in for a name too long for a title. The caption always shows
the name. Each platform gets the title and the caption with its own hashtags, of the match's kind, within its limits.
"""

import random
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, Field

from autohighlights_common.settings import (
    MAX_CAPTION_LENGTH,
    MAX_DESCRIPTION_BYTES,
    MAX_TITLE_LENGTH,
    KindSettings,
    MetadataJobSettings,
    ShortsMetadataSettings,
    fill,
    short_caption,
    short_description,
    utf16_length,
)

from errors import MetadataFailed
from phrases import choose_title
from writer import (
    EXAMPLES,
    KINDS,
    MODE_RULE,
    NAME,
    TITLES,
    NothingUsable,
    Unusable,
    ask_until_usable,
    mode_as_placeholder,
    problem_in,
    usable_text,
)

INSTRUCTIONS = """\
You write the text of vertical short videos for a Rocket League channel, for YouTube Shorts, Instagram Reels and
TikTok, in the language "{language}". Each short shows the goals that a professional player scored in one match, from
their point of view, one after the other. {kind}

Rules:
- Write everything in the language "{language}", as its Rocket League players talk, with correct spelling and accents.
- Write {name} where the player's name goes, exactly like that, with the braces. You don't know their name, and it may
  become "{stand_in}", so each sentence must read well with a name or with "{stand_in}".
{mode_rule}
- You are the channel, not the player: talk about {name} in the third person.
- The titles are hooks that make people stop scrolling: bold, surprising, a bit provocative, with the energy of a viral
  clip. Taking a risk is good; being mean is not.
- Each title has {name} exactly once, at most 60 characters, and no hashtags or emojis. Write {titles} titles, each
  with a different idea, in the style of the examples and in your own words. Never copy an example.
- The caption is plain text for the viewer: 1 short sentence on what they can learn from these goals, such as how
  {name} finishes or prepares a goal, then one that asks them to follow the channel so they don't miss a video, in the
  style of the example and in your own words. It can use {name} and a few emojis.
- Say only what you are told: who scored and how many goals, with only that number. Never name a move, a trick or a
  moment you weren't told about, such as a double tap, a ceiling shot, an overtime goal, an assist or a flip reset.
  Never say who won, the score, records or rivals, nor that the match is new or recent: it may be old.
- Never write these words, which would be false here: {banned}.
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
    """What a short's text may say: the player's name, as `plain_name` cleans it, how many goals the short has, all
    theirs, from one match, and that match's playlist, one of the settings' kinds."""

    name: str
    goals: int
    playlist: str


@dataclass(frozen=True)
class ShortText:
    """A short's text on each platform."""

    title: str
    youtube_description: str
    instagram_caption: str
    tiktok_caption: str
    # Why it comes from the settings, when the LLM wrote nothing usable.
    warning: str | None = None


def write_short_text(facts: ShortFacts, used_titles: Collection[str], settings: MetadataJobSettings, ask: AskShortLlm,
                     sleep: Callable[[float], None] = time.sleep) -> ShortText:
    """The text of a short with `facts`, with a title that isn't one of `used_titles` while one is left. The LLM is
    asked again, up to the settings' `retries`, while it gives nothing usable. Raises MetadataFailed if the settings'
    text doesn't fit either."""
    shorts, llm = settings.metadata.shorts, settings.metadata.llm
    kind = settings.metadata.kinds[facts.playlist]
    banned_words = [*llm.banned_words, *kind.banned_words]
    phrases = phrases_for(facts, shorts)
    title_name = facts.name if len(facts.name) <= shorts.max_name_length else shorts.name_stand_in
    told = [f"goals by {NAME} in the short: {facts.goals}"]
    instructions = fill(INSTRUCTIONS, language=settings.channel.language, kind=KINDS[facts.playlist],
                        mode_rule=fill(MODE_RULE, mode_text=kind.mode), titles=TITLES, stand_in=shorts.name_stand_in,
                        banned=", ".join(kind.banned_words))

    def attempt() -> ShortText:
        draft = ask(instructions, question(told, phrases, shorts.caption))
        if hashtagged := [text for text in (*draft.titles, draft.caption) if "#" in text]:
            raise Unusable(f"it has hashtags, which only the settings give: {hashtagged[0]!r}")
        titles = usable_titles(draft.titles, {"name": title_name, "mode": kind.mode}, [str(facts.goals)], phrases,
                               banned_words)
        caption = usable_text(draft.caption, {"name": facts.name, "mode": kind.mode}, [str(facts.goals)],
                              shorts.caption, banned_words, "caption")
        return platform_texts(choose_short_title(title_name, used_titles, titles, shorts), caption, kind)

    try:
        return ask_until_usable(attempt, llm.retries, sleep)
    except NothingUsable as error:
        problem = str(error)
    filled = [fill(phrase, goals=facts.goals, mode=kind.mode) for phrase in phrases]
    title = choose_short_title(title_name, used_titles, filled, shorts)
    try:
        text = platform_texts(title, fill(shorts.caption, name=facts.name, mode=kind.mode), kind)
    except Unusable as error:
        raise MetadataFailed(f"The LLM gave nothing usable, and the text of settings.toml doesn't fit: "
                             f"{error}") from None
    return ShortText(text.title, text.youtube_description, text.instagram_caption, text.tiktok_caption,
                     f"The title and caption come from settings.toml: {problem}")


def usable_titles(titles: Sequence[str], values: Mapping[str, str], numbers: Collection[str], phrases: Collection[str],
                  banned_words: Collection[str]) -> list[str]:
    """The titles that can be used, still with {name} and with the other `values` filled in. Raises Unusable, with what
    is wrong with each, if none can."""
    usable, problems = [], []
    copied = {phrase.casefold() for phrase in phrases}
    for title in (" ".join(title.split()) for title in titles):
        checked = mode_as_placeholder(title, values["mode"])
        problem = problem_in(checked, values, numbers, banned_words)
        if problem is None and title.count(NAME) != 1:
            problem = f"it doesn't have {NAME} exactly once"
        if problem is None and len(fill(title, **values)) > MAX_TITLE_LENGTH:
            problem = f"it is longer than {MAX_TITLE_LENGTH} characters with the player's name"
        if problem is None and checked.casefold() in copied:
            problem = "it copies an example"
        if problem is None:
            usable.append(fill(title, **{key: value for key, value in values.items() if key != "name"}))
        else:
            problems.append(f"{title!r}: {problem}")
    if not usable:
        raise Unusable(f"no title can be used: {'; '.join(problems)}")
    return usable


def phrases_for(facts: ShortFacts, shorts: ShortsMetadataSettings) -> list[str]:
    """The settings' titles for a short like this one: of one goal, or of several goals."""
    return shorts.one_goal_phrases if facts.goals == 1 else shorts.several_goals_phrases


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


def platform_texts(title: str, caption: str, kind: KindSettings) -> ShortText:
    """Each platform's text, from the title, the caption and the platform's hashtags of the match's kind. Raises
    Unusable if one is past its platform's limit."""
    text = ShortText(title, short_description(caption, kind.youtube_hashtags),
                     short_caption(title, caption, kind.instagram_hashtags),
                     short_caption(title, caption, kind.tiktok_hashtags))
    problems = [f"the {platform} caption is longer than {MAX_CAPTION_LENGTH} characters"
                for platform, caption in (("Instagram", text.instagram_caption), ("TikTok", text.tiktok_caption))
                if utf16_length(caption) > MAX_CAPTION_LENGTH]
    if len(text.youtube_description.encode()) > MAX_DESCRIPTION_BYTES:
        problems.append(f"the YouTube description is longer than {MAX_DESCRIPTION_BYTES} bytes")
    if problems:
        raise Unusable("; ".join(problems))
    return text
