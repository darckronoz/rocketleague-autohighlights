"""The video's YouTube title, from the phrases of the settings with the POV player's name."""

import random
from collections.abc import Callable, Collection, Sequence

from autohighlights_common.settings import MAX_TITLE_LENGTH

from errors import MetadataFailed


def clean_name(name: str) -> str:
    """The player's name as titles can show it: YouTube does not allow < or > in a title, and runs of spaces are
    squeezed into one."""
    cleaned = " ".join(name.replace("<", "").replace(">", "").split())
    if not cleaned:
        raise MetadataFailed(f"The POV player's name {name!r} has nothing a title can show.")
    return cleaned


def choose_title(name: str, used_titles: Collection[str], phrases: Sequence[str], tag: str,
                 choose: Callable[[Sequence[str]], str] = random.choice) -> str:
    """A title for a video of `name`: one of `phrases` with the name as {name}, then `tag` if it still fits.

    A phrase already used for `name` is only chosen again once every phrase has been, so the player's videos do not
    share a title.
    """
    titles = [title for title in (phrase.replace("{name}", name) for phrase in phrases)
              if len(title) <= MAX_TITLE_LENGTH]
    if not titles:
        raise MetadataFailed(f"The POV player's name {name!r} is too long for any title.")
    used = {title.removesuffix(tag) for title in used_titles}
    title = choose([title for title in titles if title not in used] or titles)
    tagged = title + tag
    return tagged if len(tagged) <= MAX_TITLE_LENGTH else title
