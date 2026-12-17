from pathlib import Path

import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchFile, MatchFolder, Player
from autohighlights_common.settings import UploaderJobSettings, UploaderSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import PendingUpload

from upload_video import exit_on_youtube_error, saved_file, set_thumbnail, youtube_exit
from youtube import UploadIncomplete, UploadSessionExpired, YouTubeError

SETTINGS = example_settings(UploaderJobSettings).uploader
THUMBNAIL_RETRY_SECONDS = SETTINGS.thumbnail_retry_seconds
UPLOAD = PendingUpload(7, Player("tom", "steam", "1"), "Title", "Description")
YOUTUBE_ID = "dQw4w9WgXcQ"
THUMBNAIL = Path("thumbnail.png")


class FakeMatches:
    def __init__(self, *files: MatchFile):
        self.calls: list[tuple] = []
        self.files = list(files)

    def video_files(self, video_id: int) -> list[MatchFile]:
        assert video_id == UPLOAD.id
        return self.files

    def mark_thumbnail_set(self, video_id: int) -> None:
        self.calls.append(("thumbnail_set", video_id))

    def skip_thumbnail(self, video_id: int, warning: str) -> None:
        self.calls.append(("skip_thumbnail", video_id, warning))

    def mark_video_failed(self, video_id: int, error: str) -> None:
        self.calls.append(("failed", video_id, error))


class FakeYouTube:
    """Answers each thumbnails.set with the next of `errors`, or sets it once they run out."""

    def __init__(self, *errors: YouTubeError):
        self.errors = list(errors)
        self.thumbnails: list[tuple[str, Path]] = []

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        self.thumbnails.append((video_id, image))
        if self.errors:
            raise self.errors.pop(0)


def refused() -> YouTubeError:
    return YouTubeError(400, "invalidImage", "The provided image content is invalid.")


def thumbnail_set(youtube: FakeYouTube, matches: FakeMatches, sleeps: list[float],
                  settings: UploaderSettings = SETTINGS) -> str | None:
    return set_thumbnail(matches, youtube, UPLOAD, YOUTUBE_ID, THUMBNAIL, settings, sleeps.append)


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


def test_set_thumbnail_marks_it_set():
    youtube, matches, sleeps = FakeYouTube(), FakeMatches(), []

    assert thumbnail_set(youtube, matches, sleeps) is None
    assert youtube.thumbnails == [(YOUTUBE_ID, THUMBNAIL)]
    assert matches.calls == [("thumbnail_set", UPLOAD.id)]


def test_set_thumbnail_tries_again_when_youtube_refuses_the_image():
    youtube, matches, sleeps = FakeYouTube(refused()), FakeMatches(), []

    assert thumbnail_set(youtube, matches, sleeps) is None
    assert len(youtube.thumbnails) == 2
    assert sleeps == [THUMBNAIL_RETRY_SECONDS]
    assert matches.calls == [("thumbnail_set", UPLOAD.id)]


def test_set_thumbnail_goes_on_without_it_when_youtube_refuses_the_image_three_times(capsys):
    youtube, matches, sleeps = FakeYouTube(refused(), refused(), refused()), FakeMatches(), []

    warning = thumbnail_set(youtube, matches, sleeps)

    assert warning == ("YouTube refused the thumbnail 3 times, so the video goes public with one YouTube picks: "
                       "400 invalidImage: The provided image content is invalid.")
    assert len(youtube.thumbnails) == 3
    assert sleeps == [THUMBNAIL_RETRY_SECONDS, THUMBNAIL_RETRY_SECONDS]
    assert matches.calls == [("skip_thumbnail", UPLOAD.id, warning)]
    assert capsys.readouterr().out.count("Retrying: YouTube refused the thumbnail") == 2


def test_set_thumbnail_tries_as_often_and_waits_as_long_as_the_settings_say():
    youtube, matches, sleeps = FakeYouTube(refused(), refused()), FakeMatches(), []
    settings = SETTINGS.model_copy(update={"thumbnail_tries": 5, "thumbnail_retry_seconds": 1})

    assert thumbnail_set(youtube, matches, sleeps, settings) is None
    assert sleeps == [1, 1]


def test_set_thumbnail_tries_once_and_says_so_when_the_settings_try_it_once():
    youtube, matches, sleeps = FakeYouTube(refused()), FakeMatches(), []

    warning = thumbnail_set(youtube, matches, sleeps, SETTINGS.model_copy(update={"thumbnail_tries": 1}))

    assert warning.startswith("YouTube refused the thumbnail 1 time, so")
    assert sleeps == []


def test_set_thumbnail_fails_the_video_when_youtube_no_longer_has_the_video(capsys):
    gone = YouTubeError(404, "videoNotFound", "The video could not be found.")
    youtube, matches = FakeYouTube(gone), FakeMatches()

    with pytest.raises(SystemExit) as exited:
        thumbnail_set(youtube, matches, [])

    failure = "YouTube no longer has it: 404 videoNotFound: The video could not be found."
    assert exited.value.code == f"Video 7 (tom) marked as failed. {failure}"
    assert matches.calls == [("failed", UPLOAD.id, failure)]


def test_set_thumbnail_leaves_other_errors_to_the_caller():
    forbidden = YouTubeError(403, "forbidden", "The thumbnail can't be set for the specified video.")
    youtube, matches = FakeYouTube(forbidden), FakeMatches()

    with pytest.raises(YouTubeError, match="forbidden"):
        thumbnail_set(youtube, matches, [])

    assert matches.calls == []


def test_saved_file_is_the_one_recorded_for_the_video(tmp_path):
    """A video from before several matches made one is named after its match, not its ID."""
    matches = FakeMatches(MatchFile(MatchFolder.EDITS, "old.mp4"), MatchFile(MatchFolder.THUMBNAILS, "old.png"))
    (tmp_path / "old.png").touch()

    assert saved_file(matches, UPLOAD, MatchFolder.THUMBNAILS, tmp_path) == tmp_path / "old.png"
    assert saved_file(matches, UPLOAD, MatchFolder.EDITS, tmp_path) is None
    assert saved_file(FakeMatches(), UPLOAD, MatchFolder.THUMBNAILS, tmp_path) is None
