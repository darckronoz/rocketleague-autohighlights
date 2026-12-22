"""Titles and names as YouTube can show them, and how a title is chosen among those that can be used."""

import random
import re
from collections.abc import Callable, Collection, Sequence

from autohighlights_common.settings import MAX_TITLE_LENGTH

from errors import MetadataFailed

# A title of up to this many characters isn't cut off on phones.
PHONE_TITLE_LENGTH = 70
WORD = re.compile(r"\w+")


def clean_name(name: str) -> str:
    """The player's name as titles can show it: YouTube does not allow < or > in a title, and runs of spaces are
    squeezed into one."""
    cleaned = " ".join(name.replace("<", "").replace(">", "").split())
    if not cleaned:
        raise MetadataFailed(f"The player's name {name!r} has nothing a title can show.")
    return cleaned


def plain_name(name: str) -> str:
    """A player's name as a list of players or a short's text shows it: as a title does, and without #, so it never
    adds a hashtag."""
    return clean_name(name.replace("#", " "))


def too_similar(title: str, other: str) -> bool:
    """Whether the titles are the same but for one word at most, changed, added or left out, in any case and without
    punctuation."""
    words, others = WORD.findall(title.casefold()), WORD.findall(other.casefold())
    if len(words) == len(others):
        return sum(word != each for word, each in zip(words, others)) <= 1
    shorter, longer = sorted((words, others), key=len)
    return len(longer) - len(shorter) == 1 and any(longer[:at] + longer[at + 1:] == shorter
                                                   for at in range(len(longer)))


def new_titles(titles: Sequence[str], used_titles: Collection[str], ending: str) -> list[str]:
    """Those of `titles` too similar to none of `used_titles`, without `ending`."""
    used = [title.removesuffix(ending) for title in used_titles]
    return [title for title in titles if not any(too_similar(title, each) for each in used)]


def with_ending(titles: Sequence[str], ending: str, choose: Callable[[Sequence[str]], str] = random.choice) -> str:
    """One of `titles`, which fit YouTube's limit, with `ending`: of those that fit PHONE_TITLE_LENGTH with it, else
    YouTube's limit with it. When none does, one without it."""
    for length in (PHONE_TITLE_LENGTH, MAX_TITLE_LENGTH):
        if fitting := [title for title in titles if len(title + ending) <= length]:
            return choose(fitting) + ending
    return choose(titles)


def choose_title(name: str, used_titles: Collection[str], phrases: Sequence[str], tag: str,
                 choose: Callable[[Sequence[str]], str] = random.choice) -> str:
    """A title of `name`: one of `phrases` with the name as {name}, then `tag` if it still fits. A title already used is
    only chosen again once every one has been."""
    titles = [title for title in (phrase.replace("{name}", name) for phrase in phrases)
              if len(title) <= MAX_TITLE_LENGTH]
    if not titles:
        raise MetadataFailed(f"The POV player's name {name!r} is too long for any title.")
    used = {title.removesuffix(tag) for title in used_titles}
    title = choose([title for title in titles if title not in used] or titles)
    tagged = title + tag
    return tagged if len(tagged) <= MAX_TITLE_LENGTH else title
