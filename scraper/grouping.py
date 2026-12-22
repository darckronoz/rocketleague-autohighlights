"""Choose which saved replays make a video: several of one listed player, all of one playlist, that together last as
long as a video should. The players take turns."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import combinations
from typing import Self

from autohighlights_common.matches import PRIVATE_PLAYLIST, Player, ProPlayer, SavedReplay
from autohighlights_common.settings import ScraperSettings

# What a video lasts on top of its replays, at most: the editor's end card, and up to about 2 s per render over the
# length ballchasing gives.
EXTRA_SECONDS = 15
# How many of a player's newest replays are looked at, which bounds how many combinations are tried.
CANDIDATES = 20
# The matches of a private video are all played within this of each other, so they are one meeting of one matchup.
MATCHUP_SPAN = timedelta(hours=12)

Account = tuple[str | None, str | None]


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
    """The replays of `playlist` chosen for a video of `listed`, the player of the list. `player` is them as they were
    in the newest of the replays."""

    listed: Player
    player: ProPlayer
    playlist: str
    replays: tuple[SavedReplay, ...]


class Rotation:
    """The listed players in the order they get videos: those who never had one first, in the list's order, then the
    one whose latest video is the oldest. A player who gets a video goes to the back."""

    def __init__(self, players: Sequence[Player], last_videos: Mapping[Account, datetime]):
        def turn(index: int) -> tuple:
            last = last_videos.get(players[index].account)
            return (0, index) if last is None else (1, last, index)

        self._order = [players[index] for index in sorted(range(len(players)), key=turn)]

    def __iter__(self) -> Iterator[Player]:
        return iter(list(self._order))

    def served(self, player: Player) -> None:
        """`player` just got a video."""
        self._order.remove(player)
        self._order.append(player)


def total_seconds(replays: Sequence[SavedReplay]) -> int:
    return sum(replay.duration_seconds for replay in replays)


def choose_replays(available: Sequence[SavedReplay], rules: VideoRules, kept: Sequence[SavedReplay] = (),
                   together: Callable[[Sequence[SavedReplay]], bool] | None = None) -> tuple[SavedReplay, ...] | None:
    """The replays to add to `kept`, at least one, to make a video that follows the rules, and that `together` says
    go together if given, or None if there are none. `available` goes from the newest to the oldest. The choice with
    the newest replays is taken, then the one with the fewest, which leaves more for other videos."""
    available = available[:CANDIDATES]
    for oldest in range(len(available)):
        for others in range(rules.max_matches - len(kept)):
            for newer in combinations(available[:oldest], others):
                chosen = (*newer, available[oldest])
                replays = (*kept, *chosen)
                if rules.allow(replays) and (together is None or together(replays)):
                    return chosen
    return None


def one_matchup(replays: Sequence[SavedReplay]) -> bool:
    """Whether the replays are of one meeting of one matchup: the same players, whose accounts are all known, within
    MATCHUP_SPAN of each other."""
    accounts = {replay.player_accounts for replay in replays}
    times = [replay.played_at for replay in replays]
    return len(accounts) == 1 and None not in accounts and max(times) - min(times) <= MATCHUP_SPAN


def choose_for(playlist: str, available: Sequence[SavedReplay], rules: VideoRules,
               kept: Sequence[SavedReplay] = ()) -> tuple[SavedReplay, ...] | None:
    """The replays to add to `kept` to make a video of `playlist`, as `choose_replays` chooses them, or None.
    `available` goes from the newest to the oldest. A private video is one matchup: each replay of `available` is
    tried, newest first, with the older ones of the same players up to MATCHUP_SPAN before it, so an older matchup is
    still found when the newest can't make a video."""
    if playlist != PRIVATE_PLAYLIST:
        return choose_replays(available, rules, kept)
    for index, newest in enumerate(available):
        if newest.player_accounts is None:
            continue
        window = []
        for replay in available[index:]:
            if newest.played_at - replay.played_at > MATCHUP_SPAN:
                break
            if replay.player_accounts == newest.player_accounts:
                window.append(replay)
        if chosen := choose_replays(window, rules, kept, one_matchup):
            return chosen
    return None


def replays_of(account: Account, replays: Sequence[SavedReplay]) -> list[SavedReplay]:
    return [replay for replay in replays if any(pro.account == account for pro in replay.pro_players)]


def iter_videos(rotation: Rotation, unused: Sequence[SavedReplay], rules: VideoRules,
                playlist: str) -> Iterator[NewVideo]:
    """Yield the videos of `playlist` that `unused`, from the newest to the oldest, can make, for the players of
    `rotation` in its order: each gets one video before any gets another. A replay goes in one video only, even with
    several listed players in it."""
    left = [replay for replay in unused if replay.playlist == playlist]
    # Nothing is added to what is left, so a player who can't have a video now can't have one later either.
    without: set[Account] = set()
    while player := next((each for each in rotation if each.account not in without), None):
        chosen = choose_for(playlist, replays_of(player.account, left), rules)
        if chosen is None:
            without.add(player.account)
            continue
        left = [replay for replay in left if replay not in chosen]
        rotation.served(player)
        yield NewVideo(player, next(pro for pro in chosen[0].pro_players if pro.account == player.account), playlist,
                       chosen)
