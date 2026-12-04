from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from schedule import Schedule

BOGOTA = ZoneInfo("America/Bogota")
SLOTS = "12:00,15:00,18:00,20:00,22:00"


@pytest.fixture(scope="module")
def schedule() -> Schedule:
    return Schedule.parse("America/Bogota", SLOTS, "120")


def bogota(*args: int) -> datetime:
    return datetime(*args, tzinfo=BOGOTA)


def test_parse_reads_the_settings(schedule):
    assert schedule.zone == BOGOTA
    assert schedule.slots == (time(12), time(15), time(18), time(20), time(22))
    assert schedule.lead == timedelta(hours=2)


def test_parse_sorts_the_slots():
    assert Schedule.parse("America/Bogota", " 22:00, 12:00 ,15:30", "0").slots == (time(12), time(15, 30), time(22))


@pytest.mark.parametrize(
    ("zone", "slots", "lead", "message"),
    [
        ("Mars/Olympus", SLOTS, "120", "Unknown time zone"),
        ("America/Bogota", "12:00,25:00", "120", "Invalid slots"),
        ("America/Bogota", "noon", "120", "Invalid slots"),
        ("America/Bogota", "12:00,,15:00", "120", "Invalid slots"),
        ("America/Bogota", "12:00,12:00", "120", "more than once"),
        ("America/Bogota", SLOTS, "-5", "Invalid lead time"),
        ("America/Bogota", SLOTS, "2h", "Invalid lead time"),
    ],
)
def test_parse_rejects_invalid_settings(zone, slots, lead, message):
    with pytest.raises(ValueError, match=message):
        Schedule.parse(zone, slots, lead)


def test_next_free_slot_is_the_first_one_at_or_after_the_earliest_time(schedule):
    assert schedule.next_free_slot(bogota(2026, 12, 5, 13, 30), set()) == bogota(2026, 12, 5, 15)
    assert schedule.next_free_slot(bogota(2026, 12, 5, 15), set()) == bogota(2026, 12, 5, 15)


def test_next_free_slot_skips_taken_slots(schedule):
    taken = {bogota(2026, 12, 5, 15), bogota(2026, 12, 5, 18)}
    assert schedule.next_free_slot(bogota(2026, 12, 5, 13), taken) == bogota(2026, 12, 5, 20)


def test_next_free_slot_matches_taken_slots_in_any_time_zone(schedule):
    # The DB returns publish times in UTC. 15:00 in Bogota is 20:00 UTC.
    taken = {datetime(2026, 12, 5, 20, tzinfo=UTC)}
    assert schedule.next_free_slot(bogota(2026, 12, 5, 13), taken) == bogota(2026, 12, 5, 18)


def test_next_free_slot_rolls_over_to_the_next_day_month_and_year(schedule):
    assert schedule.next_free_slot(bogota(2026, 12, 5, 22, 1), set()) == bogota(2026, 12, 6, 12)
    assert schedule.next_free_slot(bogota(2026, 11, 30, 23), set()) == bogota(2026, 12, 1, 12)
    assert schedule.next_free_slot(bogota(2026, 12, 31, 23), set()) == bogota(2027, 1, 1, 12)


def test_next_free_slot_uses_the_schedule_time_zone(schedule):
    # 02:00 UTC on the 6th is still 21:00 on the 5th in Bogota (UTC-5).
    slot = schedule.next_free_slot(datetime(2026, 12, 6, 2, tzinfo=UTC), set())
    assert slot == bogota(2026, 12, 5, 22)
    assert slot.astimezone(UTC) == datetime(2026, 12, 6, 3, tzinfo=UTC)


def test_next_free_slot_follows_daylight_saving_time():
    new_york = ZoneInfo("America/New_York")
    schedule = Schedule.parse("America/New_York", "12:00", "0")
    # Daylight saving time starts on 2027-03-14: noon moves from 17:00 UTC to 16:00 UTC.
    before = schedule.next_free_slot(datetime(2027, 3, 13, 9, tzinfo=new_york), set())
    after = schedule.next_free_slot(datetime(2027, 3, 14, 9, tzinfo=new_york), set())
    assert before.astimezone(UTC) == datetime(2027, 3, 13, 17, tzinfo=UTC)
    assert after.astimezone(UTC) == datetime(2027, 3, 14, 16, tzinfo=UTC)


def test_next_free_slot_schedules_after_a_backlog(schedule):
    start = bogota(2026, 12, 5, 0)
    taken = {
        datetime.combine(start.date() + timedelta(days=day), slot, tzinfo=BOGOTA)
        for day in range(45)
        for slot in schedule.slots
    }
    assert schedule.next_free_slot(start, taken) == bogota(2027, 1, 19, 12)
