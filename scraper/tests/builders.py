"""Made-up replays for the tests."""

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from uuid import UUID

from autohighlights_common.matches import ProPlayer, SavedReplay

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
TOM = ProPlayer("tom", "steam", "1")
POTATO = ProPlayer("Potato", "steam", "2")


def saved(match_id: int, minutes: float, *pros: ProPlayer, days_ago: float | None = None) -> SavedReplay:
    """A saved replay `minutes` long, played `match_id` hours ago unless `days_ago` says otherwise."""
    ago = timedelta(hours=match_id) if days_ago is None else timedelta(days=days_ago)
    return SavedReplay(match_id, UUID(int=match_id), pros or (TOM,), NOW - ago, round(minutes * 60))


def ids(replays: Sequence[SavedReplay] | None) -> list[int] | None:
    return None if replays is None else [replay.match_id for replay in replays]
