"""What uploading a video and uploading a short share: the resumable upload, scheduled for the next free slot, the limit
of uploads in 24 hours, the check of how YouTube's processing went, and what each YouTube error means for the job."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import requests
from google.auth.exceptions import RefreshError, TransportError

from autohighlights_common.jobs import JobExit, counted, exit_job, is_temporary_http_status
from autohighlights_common.settings import UploaderJobSettings, UploaderSettings

from schedule import Schedule
from youtube import UploadIncomplete, UploadSessionExpired, YouTube, YouTubeError, video_resource

# YouTube refused the title or description: uploading it again would fail the same way.
METADATA_ERRORS = {"invalidTitle", "invalidDescription"}
# YouTube's daily API quota, or the channel's upload or thumbnail limit: nothing more goes up until it resets.
LIMIT_ERRORS = {"quotaExceeded", "uploadLimitExceeded", "uploadRateLimitExceeded"}
# Too many requests in a short time, or a passing fault on YouTube's side, sent with a status that doesn't say so.
TEMPORARY_ERRORS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}
ERROR_HINTS = {
    "quotaExceeded": "The project's daily API quota resets at midnight Pacific time.",
    "uploadLimitExceeded": "The channel reached its upload limit. Try again later.",
    "uploadRateLimitExceeded": "The channel set too many thumbnails in the last 24 hours. Try again later.",
    "forbidden": "Check that the signed-in account owns the channel and that the channel can use custom thumbnails.",
    "insufficientPermissions": "The refresh token lacks a scope the uploader needs. Run authorize.py again "
                               "(see uploader/README.md).",
}# What max_uploads_in_24_hours counts.
LIMIT_WINDOW = timedelta(hours=24)

# When YouTube got each video and short uploaded after a time, earliest first.
RecentUploads = Callable[[datetime], list[datetime]]


class Upload(Protocol):
    """A video or short to upload, and how far its upload got."""

    @property
    def id(self) -> int: ...

    @property
    def title(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def publish_at(self) -> datetime | None: ...

    @property
    def session_uri(self) -> str | None: ...


class Processing(Protocol):
    """A video or short YouTube has, waiting for YouTube to finish processing it."""

    @property
    def id(self) -> int: ...

    @property
    def label(self) -> str: ...

    @property
    def youtube_id(self) -> str: ...


class Uploads(Protocol):
    """Where the uploads of the videos, or those of the shorts, are recorded, by ID."""

    def taken_slots(self, since: datetime) -> set[datetime]: ...

    def start_upload(self, upload_id: int, publish_at: datetime, session_uri: str, /) -> None: ...

    def reset_upload(self, upload_id: int, /) -> None: ...

    def set_youtube_video(self, upload_id: int, youtube_id: str, /) -> None: ...

    def processing_uploads(self) -> Sequence[Processing]: ...

    def mark_uploaded(self, upload_id: int, /) -> None: ...

    def mark_upload_failed(self, upload_id: int, error: str, /) -> None: ...


def youtube_exit(error: YouTubeError) -> JobExit:
    """What kind of failure a YouTube API error is."""
    if error.reason in LIMIT_ERRORS:
        return JobExit.YOUTUBE_LIMIT
    if error.reason in TEMPORARY_ERRORS or is_temporary_http_status(error.status):
        return JobExit.TEMPORARY
    return JobExit.SETUP


@contextmanager
def exit_on_youtube_error() -> Iterator[None]:
    """YouTube failing is not the video's fault: nothing is written to the DB, and the next try picks up where this
    one stopped. The exit code says what kind of failure it is."""
    try:
        yield
    except UploadSessionExpired as error:
        exit_job(JobExit.TEMPORARY, f"{error} The next try starts a new upload.")
    except UploadIncomplete as error:
        exit_job(JobExit.TEMPORARY, f"{error} The next try resumes the upload.")
    except YouTubeError as error:
        exit_job(youtube_exit(error), f"YouTube API error: {error}. {ERROR_HINTS.get(error.reason, '')}".rstrip())
    except RefreshError as error:
        if error.retryable:
            exit_job(JobExit.TEMPORARY, f"YouTube sign-in failed for now: {error}")
        exit_job(JobExit.SETUP, f"YouTube sign-in failed: {error}. Check YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET. "
                                "If the refresh token expired, was revoked or lacks a scope the uploader needs, run "
                                "authorize.py again (see uploader/README.md).")
    except (TransportError, requests.RequestException) as error:
        exit_job(JobExit.TEMPORARY, f"Request to YouTube failed: {error}")


def check_room(recent_uploads: RecentUploads, settings: UploaderSettings) -> None:
    """Exit with JobExit.YOUTUBE_LIMIT if one more upload would go over the settings' limit for 24 hours."""
    limit = settings.max_uploads_in_24_hours
    recent = recent_uploads(datetime.now(UTC) - LIMIT_WINDOW)
    if len(recent) >= limit:
        room_at = (recent[-limit] + LIMIT_WINDOW).astimezone(settings.zone)
        exit_job(JobExit.YOUTUBE_LIMIT, f"{counted(len(recent), 'upload')} in the last 24 hours, and "
                                        f"uploader.max_uploads_in_24_hours allows {limit}. The next one fits from "
                                        f"{room_at:%Y-%m-%d %H:%M} {settings.zone.key}.")


def upload_file(uploads: Uploads, youtube: YouTube, upload: Upload, video: Path, slots: Sequence[time],
                notify_subscribers: bool, settings: UploaderJobSettings,
                recent_uploads: RecentUploads) -> tuple[str, datetime]:
    """Upload the file `video`, resuming its stored session if it can, to go public at the next free one of `slots`.
    Returns its YouTube ID and publish time. Exits with JobExit.YOUTUBE_LIMIT, before it sends anything, if the
    `recent_uploads` leave no room for it."""
    size = video.stat().st_size
    session_uri, publish_at = upload.session_uri, upload.publish_at
    if session_uri is not None:
        try:
            status = youtube.upload_status(session_uri, size)
        except UploadSessionExpired:
            status = None
        if status is not None and status.video_id is not None:
            uploads.set_youtube_video(upload.id, status.video_id)
            return status.video_id, publish_at
        # Its publish time is fixed in the session: finishing it now would publish the video at once.
        if status is None or publish_at <= datetime.now(UTC):
            print("Restarting the upload: the previous session expired or its publish time passed.")
            uploads.reset_upload(upload.id)
            session_uri = None

    uploader = settings.uploader
    # After the check of the session: an upload that is already complete is recorded, whatever the limit.
    check_room(recent_uploads, uploader)
    if session_uri is None:
        schedule = Schedule(uploader.zone, tuple(slots), uploader.lead)
        earliest = datetime.now(UTC) + schedule.lead
        publish_at = schedule.next_free_slot(earliest, uploads.taken_slots(earliest))
        resource = video_resource(upload.title, upload.description, publish_at, uploader, settings.channel.language)
        session_uri = youtube.start_upload(resource, size, notify_subscribers)
        uploads.start_upload(upload.id, publish_at, session_uri)

    youtube_id = youtube.upload(session_uri, video, uploader.upload_retries)
    uploads.set_youtube_video(upload.id, youtube_id)
    return youtube_id, publish_at


def confirm_processing(uploads: Uploads, youtube: YouTube) -> int:
    """Mark uploaded each of `uploads` YouTube finished processing, and failed each one YouTube could not process.
    Returns how many were marked failed."""
    waiting = uploads.processing_uploads()
    states = youtube.video_states([upload.youtube_id for upload in waiting])
    failed = 0
    for upload in waiting:
        state = states[upload.youtube_id]
        video = f"{upload.label}, {youtube_link(upload.youtube_id)}"
        if state.processed:
            uploads.mark_uploaded(upload.id)
            print(f"Uploaded: {video}: YouTube finished processing it.")
        elif state.processing:
            print(f"Waiting:  {video}: YouTube is still processing it.")
        else:
            reason = f" ({state.reason})" if state.reason else ""
            failure = f"YouTube reports the video as {state.upload_status}{reason}"
            uploads.mark_upload_failed(upload.id, failure)
            failed += 1
            print(f"Failed:   {video}: {failure}. Marked as failed.")
    return failed


def youtube_link(youtube_id: str) -> str:
    return f"https://youtu.be/{youtube_id}"


def print_publish_time(publish_at: datetime, zone: ZoneInfo) -> None:
    print(f"Publish:  {publish_at.astimezone(zone):%Y-%m-%d %H:%M} {zone.key} "
          f"({publish_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC)")
