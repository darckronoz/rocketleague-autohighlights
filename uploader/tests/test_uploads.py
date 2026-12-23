from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import Player
from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import PendingUpload, ProcessingUpload

from fake_youtube import SESSION_PATH, VIDEO_ID
from uploads import confirm_processing, exit_on_youtube_error, upload_file, youtube_exit
from youtube import UploadIncomplete, UploadSessionExpired, YouTube, YouTubeError

SETTINGS = example_settings(UploaderJobSettings)
LIMIT = SETTINGS.uploader.max_uploads_in_24_hours
TOM = Player("tom", "steam", "1")
UPLOAD = PendingUpload(7, TOM, "Title", "Description")


class FakeUploads:
    """The uploads' records, as the repositories keep them."""

    def __init__(self, *processing: ProcessingUpload, taken: set[datetime] = frozenset()):
        self.calls: list[tuple] = []
        self.processing = list(processing)
        self.taken = set(taken)

    def taken_slots(self, since: datetime) -> set[datetime]:
        return {slot for slot in self.taken if slot >= since}

    def start_upload(self, upload_id: int, publish_at: datetime, session_uri: str) -> None:
        self.calls.append(("start", upload_id, publish_at, session_uri))

    def reset_upload(self, upload_id: int) -> None:
        self.calls.append(("reset", upload_id))

    def set_youtube_video(self, upload_id: int, youtube_id: str) -> None:
        self.calls.append(("on_youtube", upload_id, youtube_id))

    def processing_uploads(self) -> list[ProcessingUpload]:
        return self.processing

    def mark_uploaded(self, upload_id: int) -> None:
        self.calls.append(("uploaded", upload_id))

    def mark_upload_failed(self, upload_id: int, error: str) -> None:
        self.calls.append(("failed", upload_id, error))


def send(uploads: FakeUploads, client: YouTube, upload: PendingUpload, video: Path,
         recent: Sequence[datetime] = ()) -> tuple[str, datetime]:
    return upload_file(uploads, client, upload, video, SETTINGS.uploader.slot_times, True, SETTINGS,
                       lambda since: [each for each in recent if each > since])


def hours_ago(*hours: float) -> list[datetime]:
    return [datetime.now(UTC) - timedelta(hours=each) for each in hours]


def test_a_new_upload_saves_its_session_and_slot_before_it_sends_the_file(fake, client, video, sleeps):
    uploads = FakeUploads()

    youtube_id, publish_at = send(uploads, client, UPLOAD, video)

    assert youtube_id == VIDEO_ID
    assert publish_at - datetime.now(UTC) > SETTINGS.uploader.lead - timedelta(minutes=1)
    assert publish_at.astimezone(SETTINGS.uploader.zone).time() in SETTINGS.uploader.slot_times
    assert uploads.calls == [("start", 7, publish_at, fake.url + SESSION_PATH), ("on_youtube", 7, VIDEO_ID)]
    assert fake.received == video.read_bytes()


def test_a_stopped_upload_resumes_in_its_session_and_keeps_its_slot(fake, client, video, sleeps):
    fake.received += video.read_bytes()[:1000]
    slot = datetime.now(UTC) + timedelta(hours=1)
    uploads = FakeUploads()

    started = replace(UPLOAD, publish_at=slot, session_uri=fake.url + SESSION_PATH)

    assert send(uploads, client, started, video) == (VIDEO_ID, slot)
    assert uploads.calls == [("on_youtube", 7, VIDEO_ID)]
    assert fake.received == video.read_bytes()
    assert fake.sessions == 0


def test_an_upload_that_finished_before_the_job_was_killed_is_only_recorded(fake, client, video, sleeps):
    """Even with no room left in the last 24 hours."""
    fake.complete = True
    slot = datetime.now(UTC) - timedelta(hours=1)
    uploads = FakeUploads()

    assert send(uploads, client, replace(UPLOAD, publish_at=slot, session_uri=fake.url + SESSION_PATH),
                video, hours_ago(*[1] * LIMIT)) == (VIDEO_ID, slot)
    assert uploads.calls == [("on_youtube", 7, VIDEO_ID)]


@pytest.mark.parametrize(("expired", "slot_in"), [(True, timedelta(hours=1)), (False, timedelta(minutes=-1))],
                         ids=["session expired", "slot passed"])
def test_an_upload_that_cannot_resume_starts_again_with_a_new_slot(fake, client, video, sleeps, monkeypatch, expired,
                                                                   slot_in):
    old = datetime.now(UTC) + slot_in
    fake.expired = expired
    start_upload = client.start_upload

    def start_and_revive(*args) -> str:
        fake.expired = False
        return start_upload(*args)

    monkeypatch.setattr(client, "start_upload", start_and_revive)
    uploads = FakeUploads()

    _, publish_at = send(uploads, client, replace(UPLOAD, publish_at=old, session_uri=fake.url + SESSION_PATH), video)

    assert publish_at > old
    assert [call[0] for call in uploads.calls] == ["reset", "start", "on_youtube"]


def test_an_upload_over_the_limit_of_24_hours_waits_and_sends_nothing(fake, client, video, capsys):
    uploads = FakeUploads()
    recent = hours_ago(*range(LIMIT, 0, -1))

    with pytest.raises(SystemExit) as exited:
        send(uploads, client, UPLOAD, video, recent)

    assert exited.value.code == JobExit.YOUTUBE_LIMIT
    room_at = (recent[0] + timedelta(hours=24)).astimezone(SETTINGS.uploader.zone)
    assert capsys.readouterr().err == (
        "10 uploads in the last 24 hours, and uploader.max_uploads_in_24_hours allows 10. The next one fits from "
        f"{room_at:%Y-%m-%d %H:%M} America/Bogota.\n")
    assert (uploads.calls, fake.requests) == ([], [])


def test_a_stopped_upload_over_the_limit_keeps_its_session_for_a_later_run(fake, client, video):
    uploads = FakeUploads()
    started = replace(UPLOAD, publish_at=datetime.now(UTC) + timedelta(hours=1), session_uri=fake.url + SESSION_PATH)

    with pytest.raises(SystemExit):
        send(uploads, client, started, video, hours_ago(*[1] * LIMIT))

    assert (uploads.calls, fake.received) == ([], b"")


def test_the_uploads_of_more_than_24_hours_ago_leave_room(fake, client, video, sleeps):
    youtube_id, _ = send(FakeUploads(), client, UPLOAD, video, hours_ago(24.1, *[1] * (LIMIT - 1)))

    assert youtube_id == VIDEO_ID


def test_the_processing_check_marks_what_youtube_says_of_each_one(client, fake, capsys):
    uploads = FakeUploads(*(ProcessingUpload(number, TOM, f"id{number}") for number in range(1, 5)))
    fake.videos = {"id1": {"uploadStatus": "processed"}, "id2": {"uploadStatus": "uploaded"},
                   "id3": {"uploadStatus": "rejected", "rejectionReason": "duplicate"}}

    assert confirm_processing(uploads, client) == 2

    assert uploads.calls == [("uploaded", 1), ("failed", 3, "YouTube reports the video as rejected (duplicate)"),
                             ("failed", 4, "YouTube reports the video as deleted")]
    assert "Waiting:  2 (tom), https://youtu.be/id2" in capsys.readouterr().out


def test_the_processing_check_asks_youtube_nothing_when_nothing_waits(client, fake):
    assert confirm_processing(FakeUploads(), client) == 0
    assert fake.requests == []


@pytest.mark.parametrize(("status", "reason", "code"), [
    (403, "quotaExceeded", JobExit.YOUTUBE_LIMIT),
    (400, "uploadLimitExceeded", JobExit.YOUTUBE_LIMIT),
    (429, "uploadRateLimitExceeded", JobExit.YOUTUBE_LIMIT),
    (403, "rateLimitExceeded", JobExit.TEMPORARY),
    (429, "", JobExit.TEMPORARY),
    (503, "backendError", JobExit.TEMPORARY),
    (500, "", JobExit.TEMPORARY),
    (401, "authError", JobExit.SETUP),
    (403, "forbidden", JobExit.SETUP),
    (403, "insufficientPermissions", JobExit.SETUP),
    (400, "invalidImage", JobExit.SETUP),
])
def test_youtube_exit_sorts_api_errors(status, reason, code):
    assert youtube_exit(YouTubeError(status, reason, "message")) == code


@pytest.mark.parametrize(("error", "code", "message"), [
    (YouTubeError(403, "quotaExceeded", "Quota used up"), JobExit.YOUTUBE_LIMIT,
     "YouTube API error: 403 quotaExceeded: Quota used up. The project's daily API quota resets at midnight Pacific "
     "time."),
    (UploadSessionExpired("The YouTube upload session expired."), JobExit.TEMPORARY,
     "The YouTube upload session expired. The next try starts a new upload."),
    (UploadIncomplete("The upload did not finish after 10 retries."), JobExit.TEMPORARY,
     "The upload did not finish after 10 retries. The next try resumes the upload."),
    (TransportError("connection reset"), JobExit.TEMPORARY, "Request to YouTube failed: connection reset"),
    (requests.ConnectionError("refused"), JobExit.TEMPORARY, "Request to YouTube failed: refused"),
    (RefreshError("server error", retryable=True), JobExit.TEMPORARY, "YouTube sign-in failed for now: server error"),
])
def test_exit_on_youtube_error_exits_with_the_failure_kind(error, code, message, capsys):
    with pytest.raises(SystemExit) as exited, exit_on_youtube_error():
        raise error

    assert exited.value.code == code
    assert capsys.readouterr().err.strip() == message


def test_exit_on_youtube_error_stops_on_a_sign_in_that_retrying_cannot_fix(capsys):
    with pytest.raises(SystemExit) as exited, exit_on_youtube_error():
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    assert exited.value.code == JobExit.SETUP
    assert "run authorize.py again" in capsys.readouterr().err
