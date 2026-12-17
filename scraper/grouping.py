"""Choose which saved replays make a video: several of one player that together last as long as a video should."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Self

from autohighlights_common.matches import ProPlayer, SavedReplay
from autohighlights_common.settings import ScraperSettings

# What a video lasts on top of its replays, at most: the editor's end card, and up to about 2 s per render over the
# length ballchasing gives.
EXTRA_SECONDS = 15
# How many of a player's newest replays are looked at, which bounds how many combinations are tried.
CANDIDATES = 20


@dataclass(frozen=True)
class VideoRules:
    """What the replays of a video must add up to."""

    min_seconds: int
    max_seconds: int
    min_matches: int
    max_matches: int

    @classmethod
    def from_settings(cls, settings: ScraperSettings) -> Self:
        return cls(settings.min_video_minutes * 60, settings.max_video_minutes * 60 - EXTRA_SECONDS,
                   settings.min_matches, settings.max_matches)

    def allow(self, replays: Sequence[SavedReplay]) -> bool:
        return (self.min_matches <= len(replays) <= self.max_matches
                and self.min_seconds <= total_seconds(replays) <= self.max_seconds)


@dataclass(frozen=True)
class NewVideo:
    """The replays chosen for a video of `player`."""

    player: ProPlayer
    replays: tuple[SavedReplay, ...]


def total_seconds(replays: Sequence[SavedReplay]) -> int:
    return sum(replay.duration_seconds for replay in replays)


def choose_replays(available: Sequence[SavedReplay], rules: VideoRules,
                   kept: Sequence[SavedReplay] = ()) -> tuple[SavedReplay, ...] | None:
    """The replays to add to `kept`, at least one, to make a video that follows the rules, or None if there are none.
    `available` goes from the newest to the oldest. The choice with the newest replays is taken, then the one with the
    fewest, which leaves more for other videos."""
    available = available[:CANDIDATES]
    for oldest in range(len(available)):
        for others in range(rules.max_matches - len(kept)):
            for newer in combinations(available[:oldest], others):
                chosen = (*newer, available[oldest])
                if rules.allow((*kept, *chosen)):
                    return chosen
    return None


def replays_of(account: tuple[str | None, str | None], replays: Sequence[SavedReplay]) -> list[SavedReplay]:
    return [replay for replay in replays if any(pro.account == account for pro in replay.pro_players)]


def iter_videos(unused: Sequence[SavedReplay], rules: VideoRules) -> Iterator[NewVideo]:
    """Yield the videos that `unused`, from the newest to the oldest, can make. The player with the newest replay goes
    first, and each player gets one video before any gets another. A replay goes in one video only, even with several
    pro players in it."""
    # Each player at the place of their newest replay, and as they were in it.
    players: dict[tuple[str | None, str | None], ProPlayer] = {}
    for replay in unused:
        for pro in replay.pro_players:
            players.setdefault(pro.account, pro)
    left = list(unused)
    while players:
        for account, player in list(players.items()):
            chosen = choose_replays(replays_of(account, left), rules)
            if chosen is None:
                # Nothing is added to what is left, so this player can't have another video.
                del players[account]
                continue
            left = [replay for replay in left if replay not in chosen]
            yield NewVideo(player, chosen)
