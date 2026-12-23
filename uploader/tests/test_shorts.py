import json
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from autohighlights_common.highlights import PendingShortUpload
from autohighlights_common.jobs import JobExit
from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.testing import example_settings

from fake_youtube import VIDEO_ID
from shorts import upload_next_short

SETTINGS = example_settings(UploaderJobSettings)
SLOTS, ZONE = SETTINGS.uploader.shorts_slot_times, SETTINGS.uploader.zone
CONTENT = b"a short's file"


class FakeShorts:
    """The shorts waiting for their upload, oldest first, as HighlightRepository keeps them."""

    def __init__(self, folder: Path, count: int = 1):
        self.waiting = {}
        for number in range(1, count + 1):
            key = f"v7-m{number}-abcdef12"
            package = folder / "ready" / key
            package.mkdir(parents=True)
            (package / "short.mp4").write_bytes(CONTENT)
            self.waiting[number] = PendingShortUpload(number, key, f"Golazo {number}", f"Descripción {number}",
                                                      f"ready/{key}/short.mp4")
        self.slots: dict[int, datetime] = {}
        self.on_youtube: dict[int, str] = {}
        self.uploaded_at: list[datetime] = []
        self.failed: dict[int, str] = {}

    def next_upload(self, skip: Collection[int] = ()) -> PendingShortUpload | None:
        return next((each for each in self.waiting.values() if each.id not in skip), None)

    def taken_slots(self, since: datetime) -> set[datetime]:
        return {slot for slot in self.slots.values() if slot >= since}

    def start_upload(self, short_id: int, publish_at: datetime, session_uri: str) -> None:
        self.slots[short_id] = publish_at
        self.waiting[short_id] = replace(self.waiting[short_id], publish_at=publish_at, session_uri=session_uri)

    def set_youtube_video(self, short_id: int, youtube_id: str) -> None:
        del self.waiting[short_id]
        self.on_youtube[short_id] = youtube_id
        self.uploaded_at.append(datetime.now(UTC))

    def mark_upload_failed(self, short_id: int, error: str) -> None:
        del self.waiting[short_id]
        self.failed[short_id] = error


@pytest.fixture
def upload(tmp_path, client, sleeps):
    """Runs the job once for the given shorts, with these videos uploaded in the last hour."""

    def run(shorts: FakeShorts, skip: Collection[int] = (), videos: int = 0) -> None:
        recent = [datetime.now(UTC) - timedelta(hours=1)] * videos
        upload_next_short(shorts, client, SETTINGS, tmp_path, lambda since: [*recent, *shorts.uploaded_at], skip)

    return run


def test_a_short_goes_up_private_with_its_saved_text_at_the_next_free_shorts_slot(tmp_path, fake, upload, capsys):
    shorts = FakeShorts(tmp_path)

    upload(shorts)

    [insert] = [request for request in fake.requests if request.method == "POST"]
    body = json.loads(insert.body)
    slot = shorts.slots[1]
    assert insert.query["part"] == ["snippet,status,paidProductPlacementDetails"]
    assert insert.query["notifySubscribers"] == ["false"]
    assert (body["snippet"]["title"], body["snippet"]["description"]) == ("Golazo 1", "Descripción 1")
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == f"{slot.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"
    assert body["paidProductPlacementDetails"] == {"hasPaidProductPlacement": False}
    assert slot.astimezone(ZONE).time() in SLOTS
    assert fake.received == CONTENT
    assert shorts.on_youtube == {1: VIDEO_ID}
    assert (tmp_path / "ready" / "v7-m1-abcdef12" / "short.mp4").is_file()
    assert f"Link:     https://youtu.be/{VIDEO_ID}" in capsys.readouterr().out


def test_a_backlog_of_shorts_fills_the_slots_of_the_following_days(tmp_path, upload):
    shorts = FakeShorts(tmp_path, count=7)

    for _ in range(7):
        upload(shorts)

    slots = [slot.astimezone(ZONE) for slot in shorts.slots.values()]
    assert slots == sorted(set(slots))
    assert {slot.time() for slot in slots} == set(SLOTS)
    assert slots[len(SLOTS)] - slots[0] == timedelta(days=1)
    assert slots[2 * len(SLOTS)] - slots[0] == timedelta(days=2)


def test_with_the_day_s_video_and_9_shorts_uploaded_the_next_short_waits(tmp_path, upload):
    shorts = FakeShorts(tmp_path, count=10)
    for _ in range(9):
        upload(shorts, videos=1)

    with pytest.raises(SystemExit) as exited:
        upload(shorts, videos=1)

    assert exited.value.code == JobExit.YOUTUBE_LIMIT
    assert (len(shorts.on_youtube), list(shorts.waiting), shorts.failed) == (9, [10], {})


def test_a_short_to_skip_is_left_for_later(tmp_path, upload):
    shorts = FakeShorts(tmp_path, count=2)

    upload(shorts, skip={1})

    assert (list(shorts.on_youtube), list(shorts.waiting)) == ([2], [1])


def test_a_short_whose_package_was_deleted_is_never_uploaded(tmp_path, fake, upload):
    shorts = FakeShorts(tmp_path, count=2)
    package = tmp_path / "ready" / "v7-m1-abcdef12"
    (package / "short.mp4").unlink()
    package.rmdir()

    with pytest.raises(SystemExit) as exited:
        upload(shorts)

    assert exited.value.code == ("The short v7-m1-abcdef12 is marked as failed. Its package was deleted before it was "
                                 "uploaded.")
    assert shorts.failed == {1: "Its package was deleted before it was uploaded."}
    assert fake.requests == []


def test_a_wrong_shorts_folder_stops_the_job_and_fails_no_short(tmp_path, upload, capsys):
    shorts = FakeShorts(tmp_path / "elsewhere")

    with pytest.raises(SystemExit) as exited:
        upload(shorts)

    assert exited.value.code == JobExit.SETUP
    assert "Check folders.shorts in settings.toml." in capsys.readouterr().err
    assert (list(shorts.waiting), shorts.failed) == ([1], {})


def test_a_short_whose_text_youtube_refuses_is_failed(tmp_path, fake, upload):
    error = {"code": 400, "message": "Bad title", "errors": [{"reason": "invalidTitle"}]}
    fake.failures.append((400, {"error": error}))
    shorts = FakeShorts(tmp_path)

    with pytest.raises(SystemExit):
        upload(shorts)

    assert shorts.failed == {1: "YouTube refused its title or description: 400 invalidTitle: Bad title"}


def test_nothing_waits(tmp_path, fake, upload, capsys):
    upload(FakeShorts(tmp_path, count=0))

    assert capsys.readouterr().out == "No ready shorts to upload.\n"
    assert fake.requests == []
