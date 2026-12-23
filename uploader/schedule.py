"""The publish slots: the same local times every day, at least a lead time after the upload starts."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Schedule:
    zone: ZoneInfo
    # Sorted local times of day.
    slots: tuple[time, ...]
    # The least time between the start of an upload and its slot. It covers the upload and YouTube's processing.
    lead: timedelta

    def next_free_slot(self, earliest: datetime, taken: Collection[datetime]) -> datetime:
        """The first slot at or after `earliest` that is not in `taken`."""
        day = earliest.astimezone(self.zone).date()
        while True:
            for slot in self.slots:
                candidate = datetime.combine(day, slot, tzinfo=self.zone)
                if candidate >= earliest and candidate not in taken:
                    return candidate
            day += timedelta(days=1)
