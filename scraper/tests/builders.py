"""Made-up replays for the tests."""

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from uuid import UUID

from autohighlights_common.matches import PRIVATE_PLAYLIST, Player, ProPlayer, SavedReplay

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
RANKED = "ranked-doubles"
PRIVATE = PRIVATE_PLAYLIST
TOM = ProPlayer("tom", "steam", "1")
POTATO = ProPlayer("Potato", "steam", "2")
ZEN = ProPlayer("Zen", "steam", "3")
# The accounts of two private matchups of tom's, 3 on each team.
MATCHUP = ("steam:1", "steam:11", "steam:12", "steam:13", "steam:14", "steam:15")
OTHER_MATCHUP = ("steam:1", "steam:21", "steam:22", "steam:23", "steam:24", "steam:25")


def saved(match_id: int, minutes: float, *pros: ProPlayer, days_ago: float | None = None,
          hours_ago: float | None = None, playlist: str = RANKED,
          accounts: tuple[str, ...] | None = None) -> SavedReplay:
    """A saved replay `minutes` long, played `match_id` hours ago unless `days_ago` or `hours_ago` says otherwise. A
    private one has the accounts of MATCHUP unless `accounts` says otherwise."""
    ago = timedelta(days=days_ago) if days_ago is not None else timedelta(hours=match_id if hours_ago is None
                                                                          else hours_ago)
    if playlist == PRIVATE and accounts is None:
        accounts = MATCHUP
    return SavedReplay(match_id, UUID(int=match_id), pros or (TOM,), NOW - ago, round(minutes * 60), playlist,
                       accounts)


def listed_players(*pros: ProPlayer) -> tuple[Player, ...]:
    """The players of the list, as the settings give them."""
    return tuple(Player(pro.name, pro.platform, pro.platform_id) for pro in pros)


def ids(replays: Sequence[SavedReplay] | None) -> list[int] | None:
    return None if replays is None else [replay.match_id for replay in replays]
