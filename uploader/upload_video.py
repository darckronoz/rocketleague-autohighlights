"""Mark uploaded the videos YouTube finished processing. Then upload the next edited video that has a title and
description to YouTube, scheduled for the next free publish slot, and set its thumbnail."""

import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import requests
from google.auth.exceptions import RefreshError, TransportError

from autohighlights_common.jobs import (
    JobExit,
    counted,
    exit_job,
    exit_on_error,
    is_temporary_http_status,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import MatchFolder
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import UploaderJobSettings, UploaderSettings
from autohighlights_common.videos import PendingUpload, VideoStatus

from schedule import Schedule
from youtube import (
    UploadIncomplete,
    UploadSessionExpired,
    YouTube,
    YouTubeError,
    authorized_session,
    check_sign_in,
    video_resource,
)

# Held while a run lasts: one uploader at a time, so two never pick the same slot.
JOB_LOCK = "uploader"
# YouTube refused the video's own title or description: uploading it again would fail the same way.
METADATA_ERRORS = {"invalidTitle", "invalidDescription"}
# YouTube's daily API quota, or the channel's upload or thumbnail limit: nothing more goes up until it resets.
LIMIT_ERRORS = {"quotaExceeded", "uploadLimitExceeded", "uploadRateLimitExceeded"}
# Too many requests in a short time, or a passing fault on YouTube's side, sent with a status that doesn't say so.
TEMPORARY_ERRORS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}
# thumbnails.set: YouTube refused the image, or no longer has the video.
INVALID_IMAGE = "invalidImage"
VIDEO_NOT_FOUND = "videoNotFound"
ERROR_HINTS = {
    "quotaExceeded": "The project's daily API quota resets at midnight Pacific time.",
    "uploadLimitExceeded": "The channel reached its upload limit. Try again later.",
    "uploadRateLimitExceeded": "The channel set too many thumbnails in the last 24 hours. Try again later.",
    "forbidden": "Check that the signed-in account owns the channel and that the channel can use custom thumbnails.",
    "insufficientPermissions": "The refresh token lacks a scope the uploader needs. Run authorize.py again "
                               "(see uploader/README.md).",
}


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


def fail_upload(matches: MatchRepository, upload: PendingUpload, failure: str) -> NoReturn:
    matches.mark_video_failed(upload.id, failure)
    sys.exit(f"Video {upload.label} marked as failed. {failure}")


def set_thumbnail(matches: MatchRepository, youtube: YouTube, upload: PendingUpload, youtube_id: str, thumbnail: Path,
                  settings: UploaderSettings, sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Give the video its thumbnail. If YouTube refuses the image as many times as the settings try it, the video goes
    out with one YouTube picks: returns the warning stored with it then. Fails the video if YouTube no longer has it."""
    tries = settings.thumbnail_tries
    for attempt in range(1, tries + 1):
        try:
            youtube.set_thumbnail(youtube_id, thumbnail)
        except YouTubeError as error:
            if error.reason == VIDEO_NOT_FOUND:
                fail_upload(matches, upload, f"YouTube no longer has it: {error}")
            if error.reason != INVALID_IMAGE:
                raise
            refused = error
        else:
            matches.mark_thumbnail_set(upload.id)
            return None
        if attempt < tries:
            print(f"Retrying: YouTube refused the thumbnail: {refused}. Try {attempt + 1} of {tries} in "
                  f"{settings.thumbnail_retry_seconds} s.", flush=True)
            sleep(settings.thumbnail_retry_seconds)
    warning = (f"YouTube refused the thumbnail {counted(tries, 'time')}, so the video goes public with one YouTube "
               f"picks: {refused}")
    matches.skip_thumbnail(upload.id, warning)
    return warning


def upload_video(matches: MatchRepository, youtube: YouTube, upload: PendingUpload, video: Path,
                 settings: UploaderJobSettings) -> tuple[str, datetime]:
    """Upload the video, resuming its stored session if it can. Returns its YouTube ID and publish time."""
    size = video.stat().st_size
    session_uri, publish_at = upload.session_uri, upload.publish_at
    if session_uri is not None:
        try:
            status = youtube.upload_status(session_uri, size)
        except UploadSessionExpired:
            status = None
        if status is not None and status.video_id is not None:
            matches.set_youtube_video(upload.id, status.video_id)
            return status.video_id, publish_at
        # Its publish time is fixed in the session: finishing it now would publish the video at once.
        if status is None or publish_at <= datetime.now(UTC):
            print("Restarting the upload: the previous session expired or its publish time passed.")
            matches.reset_upload(upload.id)
            session_uri = None

    uploader = settings.uploader
    if session_uri is None:
        schedule = Schedule.from_settings(uploader)
        earliest = datetime.now(UTC) + schedule.lead
        publish_at = schedule.next_free_slot(earliest, matches.taken_slots(earliest))
        resource = video_resource(upload.title, upload.description, publish_at, uploader, settings.channel.language)
        session_uri = youtube.start_upload(resource, size, uploader.notify_subscribers)
        matches.start_upload(upload.id, publish_at, session_uri)

    youtube_id = youtube.upload(session_uri, video, uploader.upload_retries)
    matches.set_youtube_video(upload.id, youtube_id)
    return youtube_id, publish_at


def confirm_processing(matches: MatchRepository, youtube: YouTube) -> int:
    """Mark uploaded each video YouTube finished processing, which leaves its files unneeded, and failed each one
    YouTube could not process. Returns how many were marked failed."""
    waiting = matches.processing_uploads()
    states = youtube.video_states([upload.youtube_id for upload in waiting])
    failed = 0
    for upload in waiting:
        state = states[upload.youtube_id]
        video = f"{upload.label}, https://youtu.be/{upload.youtube_id}"
        if state.processed:
            matches.update_video_status(upload.id, VideoStatus.UPLOADED)
            print(f"Uploaded: {video}: YouTube finished processing it.")
        elif state.processing:
            print(f"Waiting:  {video}: YouTube is still processing it.")
        else:
            reason = f" ({state.reason})" if state.reason else ""
            failure = f"YouTube reports the video as {state.upload_status}{reason}"
            matches.mark_video_failed(upload.id, failure)
            failed += 1
            print(f"Failed:   {video}: {failure}. Marked as failed.")
    return failed


def saved_file(matches: MatchRepository, upload: PendingUpload, folder: MatchFolder, directory: Path) -> Path | None:
    """The video's file in `folder`, which is mounted at `directory`, or None if it isn't there."""
    paths = [directory / file.name for file in matches.video_files(upload.id) if file.folder == folder]
    return next((path for path in paths if path.is_file()), None)


def upload_next(matches: MatchRepository, youtube: YouTube, settings: UploaderJobSettings, edits_dir: Path,
                thumbnails_dir: Path) -> None:
    """Upload the next video and set its thumbnail. YouTube processes it after that."""
    upload = matches.next_upload()
    if upload is None:
        print("No edited videos with a title and description to upload.")
        return

    # Checked before uploading, so a video never waits on YouTube without its thumbnail.
    thumbnail = saved_file(matches, upload, MatchFolder.THUMBNAILS, thumbnails_dir)
    if thumbnail is None:
        exit_job(JobExit.SETUP, f"The thumbnail of video {upload.label} was not found in {thumbnails_dir}. Check "
                                "folders.thumbnails in settings.toml, or clear the video's title so the metadata job "
                                "makes it again.")
    started = time.monotonic()
    youtube_id, publish_at = upload.youtube_id, upload.publish_at
    if youtube_id is None:
        video = saved_file(matches, upload, MatchFolder.EDITS, edits_dir)
        if video is None:
            exit_job(JobExit.SETUP, f"The edited video {upload.label} was not found in {edits_dir}. Check folders.edits "
                                    "in settings.toml.")
        try:
            youtube_id, publish_at = upload_video(matches, youtube, upload, video, settings)
        except YouTubeError as error:
            if error.reason not in METADATA_ERRORS:
                raise
            fail_upload(matches, upload, f"YouTube refused its title or description: {error}")
    warning = set_thumbnail(matches, youtube, upload, youtube_id, thumbnail, settings.uploader)

    zone = settings.uploader.zone
    local = publish_at.astimezone(zone)
    print(f"Video:    {upload.label}, https://youtu.be/{youtube_id}")
    print(f"Publish:  {local:%Y-%m-%d %H:%M} {zone.key} ({publish_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC)")
    print(f"Title:    {upload.title}")
    print(f"Took:     {time.monotonic() - started:.0f} s")
    if warning:
        print(f"Warning:  {warning}")
    print("Status:   YouTube is processing it. A later run marks it uploaded once YouTube finishes.")


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = UploaderJobSettings.from_env()
    edits_dir = Path(require_env("EDITS_DIR"))
    thumbnails_dir = Path(require_env("THUMBNAILS_DIR"))
    session = authorized_session(
        require_env("YOUTUBE_CLIENT_ID"), require_env("YOUTUBE_CLIENT_SECRET"), require_env("YOUTUBE_REFRESH_TOKEN"),
    )
    if check:
        with exit_on_error(), exit_on_youtube_error():
            MatchRepository.check_connection()
            check_sign_in(session)
        print("Ready:    the DB and the YouTube sign-in accept the settings.")
        return
    youtube = YouTube(session)

    with exit_on_error(), exit_on_youtube_error(), MatchRepository.from_env() as matches:
        if not matches.try_lock(JOB_LOCK):
            print("Another uploader is running.")
            return
        failed = confirm_processing(matches, youtube)
        upload_next(matches, youtube, settings, edits_dir, thumbnails_dir)

    if failed:
        sys.exit(f"{counted(failed, 'video')} marked as failed: YouTube could not process {'it' if failed == 1 else 'them'}.")


if __name__ == "__main__":
    main()
