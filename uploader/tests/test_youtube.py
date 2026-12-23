import json
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from google.auth.exceptions import RefreshError

from autohighlights_common.settings import UploaderJobSettings
from autohighlights_common.testing import example_settings

from fake_youtube import SESSION_PATH, VIDEO_ID
from youtube import (
    READONLY_SCOPE,
    SCOPES,
    UPLOAD_SCOPE,
    UploadIncomplete,
    UploadSessionExpired,
    VideoState,
    YouTubeError,
    check_sign_in,
    video_resource,
)

SETTINGS = example_settings(UploaderJobSettings)
RETRIES = SETTINGS.uploader.upload_retries


class FakeCredentials:
    """Gets a new access token on each refresh, with the scopes Google grants, or fails with `error`."""

    def __init__(self, granted: list[str] | None = None, error: Exception | None = None):
        self.granted = granted
        self.error = error
        self.granted_scopes: list[str] | None = None
        self.refreshes = 0

    def refresh(self, request) -> None:
        self.refreshes += 1
        if self.error:
            raise self.error
        self.granted_scopes = self.granted


def signed_in(credentials: FakeCredentials) -> SimpleNamespace:
    return SimpleNamespace(credentials=credentials)


@pytest.mark.parametrize("granted", [list(SCOPES), None])
def test_check_sign_in_gets_a_new_token_with_every_scope(granted):
    credentials = FakeCredentials(granted)

    check_sign_in(signed_in(credentials))

    assert credentials.refreshes == 1


def test_check_sign_in_raises_when_a_scope_was_not_granted():
    with pytest.raises(RefreshError, match=READONLY_SCOPE):
        check_sign_in(signed_in(FakeCredentials([UPLOAD_SCOPE])))


def test_check_sign_in_raises_when_google_refuses_the_sign_in():
    refused = RefreshError("invalid_grant: Token has been expired or revoked.")

    with pytest.raises(RefreshError) as raised:
        check_sign_in(signed_in(FakeCredentials(error=refused)))

    assert raised.value is refused


def test_video_resource_is_private_until_its_publish_time():
    publish_at = datetime(2026, 12, 5, 18, tzinfo=ZoneInfo("America/Bogota"))
    resource = video_resource("POV de SirRex", "Ranked 2v2", publish_at, SETTINGS.uploader, SETTINGS.channel.language)
    assert resource == {
        "snippet": {
            "title": "POV de SirRex",
            "description": "Ranked 2v2",
            "categoryId": "20",
            "defaultLanguage": "es",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": "2026-12-05T23:00:00Z",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
            "license": "youtube",
            "embeddable": True,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }


def test_video_resource_takes_the_youtube_fields_and_the_language_from_the_settings():
    settings = SETTINGS.uploader.model_copy(update={
        "category_id": "17", "made_for_kids": True, "contains_synthetic_media": True, "license": "creativeCommon",
        "embeddable": False, "paid_product_placement": True,
    })

    resource = video_resource("Title", "Description", datetime(2026, 12, 5, 23, tzinfo=UTC), settings, "en")

    assert (resource["snippet"]["categoryId"], resource["snippet"]["defaultLanguage"]) == ("17", "en")
    assert {name: resource["status"][name] for name in
            ("selfDeclaredMadeForKids", "containsSyntheticMedia", "license", "embeddable")} == {
        "selfDeclaredMadeForKids": True, "containsSyntheticMedia": True, "license": "creativeCommon",
        "embeddable": False,
    }
    assert resource["paidProductPlacementDetails"] == {"hasPaidProductPlacement": True}


def test_start_upload_opens_a_resumable_session(fake, client):
    resource = video_resource("Título", "Descripción", datetime(2026, 12, 5, 23, tzinfo=UTC), SETTINGS.uploader,
                              "es")

    assert client.start_upload(resource, 3_000_000_000, True) == fake.url + SESSION_PATH

    [request] = fake.requests
    assert request.query == {"uploadType": ["resumable"], "part": ["snippet,status,paidProductPlacementDetails"],
                             "notifySubscribers": ["true"]}
    assert request.headers["Content-Type"] == "application/json; charset=UTF-8"
    assert request.headers["X-Upload-Content-Length"] == "3000000000"
    assert request.headers["X-Upload-Content-Type"] == "video/mp4"
    assert json.loads(request.body) == resource


def test_start_upload_tells_youtube_not_to_notify_the_subscribers_when_the_settings_say_so(fake, client):
    resource = video_resource("t", "d", datetime(2026, 12, 5, 23, tzinfo=UTC), SETTINGS.uploader, "es")

    client.start_upload(resource, 1, False)

    assert fake.requests[0].query["notifySubscribers"] == ["false"]


def test_start_upload_raises_the_api_error_reason(fake, client):
    fake.failures.append((400, {"error": {"code": 400, "message": "Bad title", "errors": [{"reason": "invalidTitle"}]}}))

    with pytest.raises(YouTubeError) as raised:
        client.start_upload(video_resource("t", "d", datetime.now(UTC), SETTINGS.uploader, "es"), 1, True)

    assert (raised.value.status, raised.value.reason) == (400, "invalidTitle")
    assert str(raised.value) == "400 invalidTitle: Bad title"


def test_upload_sends_the_whole_video(fake, client, video, sleeps):
    assert client.upload(fake.url + SESSION_PATH, video, RETRIES) == VIDEO_ID

    assert fake.received == video.read_bytes()
    status, upload = fake.requests
    assert status.headers["Content-Range"] == f"bytes */{video.stat().st_size}"
    assert upload.headers["Content-Range"] == f"bytes 0-{video.stat().st_size - 1}/{video.stat().st_size}"
    assert upload.headers["Content-Length"] == str(video.stat().st_size)
    assert upload.headers["Content-Type"] == "video/mp4"
    assert sleeps == [0]


def test_upload_resumes_after_a_server_error(fake, client, video, sleeps):
    fake.keep = 1024 * 1024

    assert client.upload(fake.url + SESSION_PATH, video, RETRIES) == VIDEO_ID

    assert fake.received == video.read_bytes()
    resumed = fake.requests[-1]
    assert resumed.headers["Content-Range"].startswith(f"bytes {1024 * 1024}-")
    assert len(resumed.body) == video.stat().st_size - 1024 * 1024
    assert len(sleeps) == 3


def test_upload_resumes_after_a_dropped_connection(fake, client, video, sleeps):
    fake.keep = 2 * 1024 * 1024
    fake.drop_connection = True

    assert client.upload(fake.url + SESSION_PATH, video, RETRIES) == VIDEO_ID

    assert fake.received == video.read_bytes()


def test_upload_resumes_a_session_another_run_started(fake, client, video, sleeps):
    fake.received += video.read_bytes()[:500_000]

    assert client.upload(fake.url + SESSION_PATH, video, RETRIES) == VIDEO_ID

    assert fake.received == video.read_bytes()
    assert fake.requests[-1].headers["Content-Range"].startswith("bytes 500000-")


def test_upload_returns_the_video_of_a_finished_session_without_sending_it_again(fake, client, video, sleeps):
    fake.complete = True

    assert client.upload(fake.url + SESSION_PATH, video, RETRIES) == VIDEO_ID

    assert [request.headers["Content-Range"] for request in fake.requests] == [f"bytes */{video.stat().st_size}"]


def test_upload_raises_when_the_session_expired(fake, client, video, sleeps):
    fake.expired = True

    with pytest.raises(UploadSessionExpired):
        client.upload(fake.url + SESSION_PATH, video, RETRIES)


def test_upload_does_not_retry_a_client_error(fake, client, video, sleeps):
    fake.failures.append((403, {"error": {"code": 403, "message": "Quota", "errors": [{"reason": "quotaExceeded"}]}}))

    with pytest.raises(YouTubeError) as raised:
        client.upload(fake.url + SESSION_PATH, video, RETRIES)

    assert raised.value.reason == "quotaExceeded"
    assert len(fake.requests) == 1


def test_upload_retries_as_many_times_as_it_is_told(fake, client, video, sleeps):
    fake.failures.extend([(503, {})] * 3)

    with pytest.raises(UploadIncomplete, match="after 2 retries"):
        client.upload(fake.url + SESSION_PATH, video, 2)

    assert len(fake.requests) == 3
    assert len(sleeps) == 2


def test_upload_gives_up_after_the_last_retry(fake, client, video, sleeps):
    fake.failures.extend([(503, {})] * (RETRIES + 1))

    with pytest.raises(UploadIncomplete):
        client.upload(fake.url + SESSION_PATH, video, RETRIES)

    assert len(fake.requests) == RETRIES + 1
    assert len(sleeps) == RETRIES
    assert fake.received == b""


def test_set_thumbnail_uploads_the_image(fake, client, tmp_path):
    image = tmp_path / "thumbnail.png"
    image.write_bytes(b"\x89PNG fake image")

    client.set_thumbnail(VIDEO_ID, image)

    [request] = fake.requests
    assert request.query == {"videoId": [VIDEO_ID], "uploadType": ["media"]}
    assert request.headers["Content-Type"] == "image/png"
    assert request.body == image.read_bytes()


def test_set_thumbnail_raises_the_api_error_reason(fake, client, tmp_path):
    image = tmp_path / "thumbnail.png"
    image.write_bytes(b"\x89PNG fake image")
    fake.failures.append((403, {"error": {"code": 403, "message": "No", "errors": [{"reason": "forbidden"}]}}))

    with pytest.raises(YouTubeError) as raised:
        client.set_thumbnail(VIDEO_ID, image)

    assert (raised.value.status, raised.value.reason) == (403, "forbidden")


def test_video_states_reads_how_processing_went(fake, client):
    fake.videos = {
        "processed": {"uploadStatus": "processed", "privacyStatus": "private"},
        "processing": {"uploadStatus": "uploaded", "privacyStatus": "private"},
        "failed": {"uploadStatus": "failed", "failureReason": "codec"},
        "rejected": {"uploadStatus": "rejected", "rejectionReason": "duplicate"},
    }

    states = client.video_states(["processed", "processing", "failed", "rejected", "gone"])

    assert states == {
        "processed": VideoState("processed"),
        "processing": VideoState("uploaded"),
        "failed": VideoState("failed", "codec"),
        "rejected": VideoState("rejected", "duplicate"),
        "gone": VideoState("deleted"),
    }
    assert states["processed"].processed and not states["processed"].processing
    assert states["processing"].processing and not states["processing"].processed
    [request] = fake.requests
    assert (request.method, request.path) == ("GET", "/youtube/v3/videos")
    assert request.query == {"part": ["status"], "id": ["processed,processing,failed,rejected,gone"]}


def test_video_states_asks_for_at_most_50_videos_per_request(fake, client):
    video_ids = [f"video{number}" for number in range(51)]
    fake.videos = {video_id: {"uploadStatus": "processed"} for video_id in video_ids}

    states = client.video_states(video_ids)

    assert set(states) == set(video_ids)
    assert all(state.processed for state in states.values())
    assert [len(request.query["id"][0].split(",")) for request in fake.requests] == [50, 1]


def test_video_states_of_no_videos_asks_nothing(fake, client):
    assert client.video_states([]) == {}
    assert fake.requests == []


def test_video_states_raises_the_api_error_reason(fake, client):
    error = {"code": 403, "message": "No", "errors": [{"reason": "insufficientPermissions"}]}
    fake.failures.append((403, {"error": error}))

    with pytest.raises(YouTubeError) as raised:
        client.video_states([VIDEO_ID])

    assert (raised.value.status, raised.value.reason) == (403, "insufficientPermissions")
