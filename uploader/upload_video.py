"""Mark uploaded the videos, shorts and tops YouTube finished processing. Then upload the next edited video that has a title
and description to YouTube, scheduled for the next free publish slot, and set its thumbnail. With --shorts-only, only
upload the next short that waits for it (see shorts.py)."""

import sys
import time
from pathlib import Path

from autohighlights_common.highlights import HighlightRepository
from autohighlights_common.jobs import (
    JobExit,
    counted,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
    shorts_to_skip,
)
from autohighlights_common.matches import MatchFolder
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.tops import TopRepository
from autohighlights_common.videos import PendingUpload

from shorts import upload_next_short
from uploads import (
    JOB_LOCK,
    METADATA_ERRORS,
    confirm_processing,
    exit_on_youtube_error,
    fail_upload,
    print_publish_time,
    set_thumbnail,
    sign_in,
    upload_file,
    youtube_link,
)
from youtube import YouTube, YouTubeError, check_sign_in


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
    uploader = settings.uploader
    started = time.monotonic()
    youtube_id, publish_at = upload.youtube_id, upload.publish_at
    if youtube_id is None:
        video = saved_file(matches, upload, MatchFolder.EDITS, edits_dir)
        if video is None:
            exit_job(JobExit.SETUP, f"The edited video {upload.label} was not found in {edits_dir}. Check "
                                    "folders.edits in settings.toml.")
        try:
            youtube_id, publish_at = upload_file(matches, youtube, upload, video, uploader.slot_times,
                                                 uploader.notify_subscribers, settings, matches.recent_uploads)
        except YouTubeError as error:
            if error.reason not in METADATA_ERRORS:
                raise
            fail_upload(matches, upload, f"YouTube refused its title or description: {error}")
    warning = set_thumbnail(matches, youtube, upload, youtube_id, thumbnail, uploader)

    print(f"Video:    {upload.label}, {youtube_link(youtube_id)}")
    print_publish_time(publish_at, uploader.zone)
    print(f"Title:    {upload.title}")
    print(f"Took:     {time.monotonic() - started:.0f} s")
    if warning:
        print(f"Warning:  {warning}")
    print("Status:   YouTube is processing it. A later run marks it uploaded once YouTube finishes.")


def main() -> None:
    arguments = parse_job_arguments(__doc__, shorts_only=True)
    settings = UploaderJobSettings.from_env()
    if arguments.shorts_only and not settings.shorts.enabled:
        exit_job(JobExit.SETUP, "--shorts-only uploads only the shorts, and shorts are off. Set "
                                "shorts.enabled = true in settings.toml.")
    edits_dir = Path(require_env("EDITS_DIR"))
    thumbnails_dir = Path(require_env("THUMBNAILS_DIR"))
    shorts_dir = Path(require_env("SHORTS_DIR"))
    skip = shorts_to_skip()
    session = sign_in()
    if arguments.check:
        with exit_on_error(), exit_on_youtube_error():
            MatchRepository.check_connection()
            check_sign_in(session)
        print("Ready:    the DB and the YouTube sign-in accept the settings.")
        return
    youtube = YouTube(session)

    with (exit_on_error(), exit_on_youtube_error(), MatchRepository.from_env() as matches,
          HighlightRepository.from_env() as shorts, TopRepository.from_env() as tops):
        if not matches.try_lock(JOB_LOCK):
            print("Another uploader is running.")
            return
        if arguments.shorts_only:
            upload_next_short(shorts, youtube, settings, shorts_dir, matches.recent_uploads, skip)
            return
        failed = confirm_processing(matches, youtube)
        failed_shorts = confirm_processing(shorts, youtube)
        failed_tops = confirm_processing(tops, youtube)
        upload_next(matches, youtube, settings, edits_dir, thumbnails_dir)

    if total := failed + failed_shorts + failed_tops:
        kinds = [counted(count, noun)
                 for count, noun in ((failed, "video"), (failed_shorts, "short"), (failed_tops, "top")) if count]
        sys.exit(f"{' and '.join(kinds)} marked as failed: YouTube could not process {'it' if total == 1 else 'them'}.")


if __name__ == "__main__":
    main()
