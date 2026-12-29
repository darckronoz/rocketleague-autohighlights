"""Upload the video of the "Top 20 goals" in progress to YouTube, once it has its title, description and thumbnail. It
takes the next publish slot free of videos and tops, and counts toward the limit of uploads in 24 hours, as a video
does. The uploader's own run marks it uploaded once YouTube finishes processing it (see upload_video.py)."""

import time
from pathlib import Path

from autohighlights_common.jobs import JobExit, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.tops import TopRepository

from uploads import (
    JOB_LOCK,
    METADATA_ERRORS,
    RecentUploads,
    exit_on_youtube_error,
    print_publish_time,
    set_thumbnail,
    sign_in,
    upload_file,
    youtube_link,
)
from youtube import YouTube, YouTubeError, check_sign_in


def upload_next_top(tops: TopRepository, youtube: YouTube, settings: UploaderJobSettings, edits_dir: Path,
                    thumbnails_dir: Path, recent_uploads: RecentUploads) -> None:
    """Upload the top and set its thumbnail. YouTube processes it after that."""
    upload = tops.next_upload()
    if upload is None:
        print("No top with a video, title, description and thumbnail to upload.")
        return

    # Checked before uploading, so a top never waits on YouTube without its thumbnail.
    thumbnail = thumbnails_dir / upload.thumbnail
    if not thumbnail.is_file():
        exit_job(JobExit.SETUP, f"The thumbnail of {upload.label} was not found: {thumbnail}. Check folders.thumbnails "
                                "in settings.toml. If the file is gone, run --job top_metadata to make it again.")
    uploader = settings.uploader
    started = time.monotonic()
    youtube_id, publish_at = upload.youtube_id, upload.publish_at
    if youtube_id is None:
        video = edits_dir / upload.video
        if not video.is_file():
            exit_job(JobExit.SETUP, f"The video of {upload.label} was not found: {video}. Check folders.edits in "
                                    "settings.toml. If the file is gone, run --job top_edit to make it again.")
        try:
            youtube_id, publish_at = upload_file(tops, youtube, upload, video, uploader.slot_times,
                                                 uploader.notify_subscribers, settings, recent_uploads)
        except YouTubeError as error:
            if error.reason not in METADATA_ERRORS:
                raise
            tops.forget_metadata(upload.id)
            exit_job(JobExit.SETUP, f"YouTube refused the title or description of {upload.label}: {error}. Change "
                                    "metadata.top in settings.toml: the next run makes them again from it.")
    warning = set_thumbnail(tops, youtube, upload, youtube_id, thumbnail, uploader)

    print(f"Top:      {upload.number}, {youtube_link(youtube_id)}")
    print_publish_time(publish_at, uploader.zone)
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
    session = sign_in()

    with exit_on_error(), exit_on_youtube_error():
        if check:
            TopRepository.check_connection()
            check_sign_in(session)
            print("Ready:    the DB and the YouTube sign-in accept the settings.")
            return
        with MatchRepository.from_env() as matches, TopRepository.from_env() as tops:
            if not matches.try_lock(JOB_LOCK):
                exit_job(JobExit.TEMPORARY, "Another uploader is running.")
            upload_next_top(tops, YouTube(session), settings, edits_dir, thumbnails_dir, matches.recent_uploads)


if __name__ == "__main__":
    main()
