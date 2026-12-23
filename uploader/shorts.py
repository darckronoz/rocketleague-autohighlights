"""The upload of the shorts, one with each run of --shorts-only: the next short whose package is ready goes to YouTube
with the text its package has for it, scheduled for the next free one of the shorts' own slots. YouTube makes a Short of
it by its shape and length, so nothing tells YouTube that it is one.

Its package stays in <SHORTS_DIR>/ready/ either way, for the platforms you post on by hand. A short whose package you
deleted before its upload is never uploaded.
"""

import sys
import time
from collections.abc import Collection
from pathlib import Path
from typing import NoReturn

from autohighlights_common.highlights import HighlightRepository, PendingShortUpload
from autohighlights_common.jobs import JobExit, exit_job
from autohighlights_common.settings import UploaderJobSettings

from uploads import METADATA_ERRORS, RecentUploads, print_publish_time, upload_file, youtube_link
from youtube import YouTube, YouTubeError


def upload_next_short(shorts: HighlightRepository, youtube: YouTube, settings: UploaderJobSettings, shorts_dir: Path,
                      recent_uploads: RecentUploads, skip: Collection[int] = ()) -> None:
    """Upload the next short, but for those whose IDs are in `skip`. YouTube processes it after that."""
    upload = shorts.next_upload(skip)
    if upload is None:
        print("No ready shorts to upload.")
        return
    started = time.monotonic()
    print(f"Short:    {upload.key}")
    video = shorts_dir / upload.video_path
    if not video.is_file():
        ready_dir = video.parent.parent
        if not ready_dir.is_dir():
            exit_job(JobExit.SETUP, f"The folder of the shorts' packages was not found: {ready_dir}. Check "
                                    "folders.shorts in settings.toml.")
        fail_short(shorts, upload, "Its package was deleted before it was uploaded.")

    uploader = settings.uploader
    try:
        youtube_id, publish_at = upload_file(shorts, youtube, upload, video, uploader.shorts_slot_times,
                                             uploader.shorts_notify_subscribers, settings, recent_uploads)
    except YouTubeError as error:
        if error.reason not in METADATA_ERRORS:
            raise
        fail_short(shorts, upload, f"YouTube refused its title or description: {error}")
    print(f"Link:     {youtube_link(youtube_id)}")
    print_publish_time(publish_at, uploader.zone)
    print(f"Title:    {upload.title}")
    print(f"Took:     {time.monotonic() - started:.0f} s")
    print("Status:   YouTube is processing it. A later run marks it uploaded once YouTube finishes.")


def fail_short(shorts: HighlightRepository, upload: PendingShortUpload, failure: str) -> NoReturn:
    shorts.mark_upload_failed(upload.id, failure)
    sys.exit(f"The {upload.label} is marked as failed. {failure}")
