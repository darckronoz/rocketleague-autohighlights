"""What a title can say of a video, besides its player: the facts of its first match, their best one, in the order they
are preferred, and its format, which every video has."""

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from autohighlights_common.matches import Account
from autohighlights_common.settings import STAT_FACTS, StandoutStats
from autohighlights_common.videos import Video

from phrases import plain_name

# How much a title of each fact is preferred: the lower, the more. Another listed player first, then what stands out in
# the first match, then the format.
TIERS = {"rival": 1, "teammate": 1, "goals": 2, "saves": 2, "flip_resets": 2, "overtime": 2, "format": 3}


@dataclass(frozen=True)
class Fact:
    """A fact a title can say, as one of TITLE_PLACEHOLDERS, with the values of the placeholders that say it."""

    kind: str
    values: Mapping[str, str] = field(default_factory=dict)

    @property
    def tier(self) -> int:
        return TIERS[self.kind]


def video_facts(video: Video, listed_names: Mapping[Account, str], standout: StandoutStats,
                choose: Callable[[Sequence[str]], str] = random.choice) -> list[Fact]:
    """The facts of the video, from the most preferred. A rival and a teammate are one of the other listed players of
    the first match, on the other team or on the player's, with the name the scraper's list gives them. A stat counts
    from its `standout`. Without the player's stats, only the format is known."""
    match = video.matches[0]
    player = match.player_stats
    facts = []
    if player is not None:
        others = [stats for stats in match.stats.players if stats.account != player.account]
        for kind, same_team in (("rival", False), ("teammate", True)):
            if names := [plain_name(listed_names[other.account]) for other in others
                         if other.account in listed_names and (other.team == player.team) == same_team]:
                facts.append(Fact(kind, {kind: choose(names)}))
        facts += [Fact(stat, {stat: str(getattr(player, stat))}) for stat in STAT_FACTS
                  if getattr(player, stat) >= getattr(standout, stat)]
        if match.stats.overtime:
            facts.append(Fact("overtime"))
    facts.append(Fact("format"))
    return facts
