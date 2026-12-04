"""The publish slots: the same local times every day, at least a lead time after the upload starts."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Schedule:
    zone: ZoneInfo
    # Sorted local times of day.
    slots: tuple[time, ...]
    # The least time between the start of an upload and its slot. It covers the upload and YouTube's processing.
    lead: timedelta

    @classmethod
    def parse(cls, zone: str, slots: str, lead_minutes: str) -> Self:
        """Build a schedule from settings such as `America/Bogota`, `12:00,15:00,18:00` and `120`.

        Raises ValueError with the reason if a setting is invalid.
        """
        try:
            tz = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"Unknown time zone: {zone!r}. Use an IANA name such as America/Bogota.") from None

        try:
            times = [time.fromisoformat(slot.strip()) for slot in slots.split(",")]
        except ValueError:
            raise ValueError(f"Invalid slots: {slots!r}. Use 24-hour times separated by commas, "
                             "such as 12:00,15:00,18:00.") from None
        if len(set(times)) != len(times):
            raise ValueError(f"Slots appear more than once: {slots!r}.")

        if not lead_minutes.strip().isdigit():
            raise ValueError(f"Invalid lead time: {lead_minutes!r}. Use a whole number of minutes.")

        return cls(tz, tuple(sorted(times)), timedelta(minutes=int(lead_minutes)))

    def next_free_slot(self, earliest: datetime, taken: Collection[datetime]) -> datetime:
        """The first slot at or after `earliest` that is not in `taken`."""
        day = earliest.astimezone(self.zone).date()
        while True:
            for slot in self.slots:
                candidate = datetime.combine(day, slot, tzinfo=self.zone)
                if candidate >= earliest and candidate not in taken:
                    return candidate
            day += timedelta(days=1)
