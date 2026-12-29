import sys
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import upload_top
from autohighlights_common.jobs import JobExit
from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import TopUpload
from fake_youtube import SESSION_PATH, VIDEO_ID
from schedule import Schedule
from upload_top import upload_next_top
from youtube import YouTube

SETTINGS = example_settings(UploaderJobSettings)
TOP = TopUpload(4, 7, "Top #7", "0:00 Zen", "top-4.mp4", "top-4.png")


class FakeTops:
    """The DB, with one top to upload, and the slots the videos took."""

    def __init__(self, upload: TopUpload | None = TOP, taken: set[datetime] = frozenset()):
        self.upload = upload
        self.taken = taken
        self.calls: list[tuple] = []

    def next_upload(self) -> TopUpload | None:
        return self.upload

    def taken_slots(self, since: datetime) -> set[datetime]:
        return set(self.taken)

    def __getattr__(self, name: str):
        return lambda *args: self.calls.append((name, *args))


@pytest.fixture
def folders(tmp_path: Path, video: Path) -> tuple[Path, Path]:
    video.rename(tmp_path / TOP.video)
    (tmp_path / TOP.thumbnail).write_bytes(b"png")
    return tmp_path, tmp_path


def send(tops: FakeTops, client: YouTube, folders: tuple[Path, Path], recent: int = 0) -> None:
    upload_next_top(tops, client, SETTINGS, *folders, lambda since: [datetime.now(UTC)] * recent)


def paths(fake) -> list[str]:
    return [request.path for request in fake.requests]


def test_a_top_goes_up_with_its_thumbnail_at_a_slot_no_video_has(fake, client, folders, sleeps, capsys):
    uploader = SETTINGS.uploader
    free = Schedule(uploader.zone, tuple(uploader.slot_times), uploader.lead)
    first = free.next_free_slot(datetime.now(UTC) + uploader.lead, set())
    tops = FakeTops(taken={first})

    send(tops, client, folders)

    second = free.next_free_slot(first, {first})
    assert tops.calls == [("start_upload", 4, second, fake.url + SESSION_PATH), ("set_youtube_video", 4, VIDEO_ID),
                          ("mark_thumbnail_set", 4)]
    assert fake.received == (folders[0] / TOP.video).read_bytes()
    assert paths(fake)[-1] == "/upload/youtube/v3/thumbnails/set"
    assert "Title:    Top #7" in capsys.readouterr().out


def test_a_top_youtube_has_only_gets_its_thumbnail(fake, client, folders, sleeps):
    (folders[0] / TOP.video).unlink()
    tops = FakeTops(replace(TOP, publish_at=datetime.now(UTC) + timedelta(days=1), youtube_id=VIDEO_ID))

    send(tops, client, folders)

    assert tops.calls == [("mark_thumbnail_set", 4)] and paths(fake) == ["/upload/youtube/v3/thumbnails/set"]


def test_a_refused_title_is_forgotten_so_it_is_made_again(fake, client, folders, sleeps, capsys):
    fake.failures = [(400, {"error": {"message": "Bad title", "errors": [{"reason": "invalidTitle"}]}})]
    tops = FakeTops()

    with pytest.raises(SystemExit) as stopped:
        send(tops, client, folders)

    assert stopped.value.code == JobExit.SETUP and tops.calls == [("forget_metadata", 4)]
    assert "YouTube refused the title or description of top 7" in capsys.readouterr().err


def test_a_top_counts_toward_the_uploads_of_a_day(fake, client, folders, sleeps):
    tops = FakeTops()

    with pytest.raises(SystemExit) as stopped:
        send(tops, client, folders, recent=SETTINGS.uploader.max_uploads_in_24_hours)

    assert stopped.value.code == JobExit.YOUTUBE_LIMIT and tops.calls == [] and fake.requests == []


@pytest.mark.parametrize(("name", "job"), [(TOP.video, "top_edit"), (TOP.thumbnail, "top_metadata")])
def test_a_missing_file_uploads_nothing(fake, client, folders, capsys, name, job):
    (folders[0] / name).unlink()
    tops = FakeTops()

    with pytest.raises(SystemExit) as stopped:
        send(tops, client, folders)

    assert stopped.value.code == JobExit.SETUP and tops.calls == [] and fake.requests == []
    assert f"--job {job}" in capsys.readouterr().err


def test_without_a_top_to_upload_nothing_is_sent(fake, client, folders, capsys):
    send(FakeTops(None), client, folders)

    assert fake.requests == [] and capsys.readouterr().out.startswith("No top with a video")


def test_the_job_leaves_the_slots_to_an_uploader_that_runs(folders, monkeypatch):
    for name in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("EDITS_DIR", str(folders[0]))
    monkeypatch.setenv("THUMBNAILS_DIR", str(folders[1]))
    monkeypatch.setenv(UploaderJobSettings.ENV, SETTINGS.model_dump_json())
    monkeypatch.setattr(sys, "argv", ["upload_top.py"])

    class Busy:
        def try_lock(self, name: str) -> bool:
            assert name == "uploader"
            return False

    monkeypatch.setattr(upload_top.MatchRepository, "from_env", lambda: nullcontext(Busy()))
    monkeypatch.setattr(upload_top.TopRepository, "from_env", lambda: nullcontext(FakeTops()))

    with pytest.raises(SystemExit) as stopped:
        upload_top.main()

    assert stopped.value.code == JobExit.TEMPORARY
