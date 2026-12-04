import json
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
import requests

import youtube
from youtube import UploadIncomplete, UploadSessionExpired, YouTube, YouTubeError, video_resource

SESSION_PATH = "/upload/session"
VIDEO_ID = "dQw4w9WgXcQ"


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes


@dataclass
class FakeYouTube:
    """The upload side of the YouTube Data API, as the resumable upload protocol describes it."""

    url: str = ""
    requests: list[Request] = field(default_factory=list)
    received: bytearray = field(default_factory=bytearray)
    complete: bool = False
    expired: bool = False
    # Responses to send instead of the normal one, in order, as (status, JSON body).
    failures: list[tuple[int, dict]] = field(default_factory=list)
    # Bytes of the next video upload to keep before failing it with a 503 or by dropping the connection.
    keep: int | None = None
    drop_connection: bool = False

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        url = urlsplit(handler.path)
        body = handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
        request = Request(handler.command, url.path, parse_qs(url.query), dict(handler.headers), body)
        self.requests.append(request)
        if self.failures:
            self._reply(handler, *self.failures.pop(0))
        elif url.path == "/upload/youtube/v3/videos":
            self._reply(handler, 200, {}, {"Location": self.url + SESSION_PATH})
        elif url.path == "/upload/youtube/v3/thumbnails/set":
            self._reply(handler, 200, {"kind": "youtube#thumbnailSetResponse"})
        elif self.expired:
            self._reply(handler, 404, {"error": {"code": 404, "message": "Not Found", "errors": []}})
        elif request.headers["Content-Range"].startswith("bytes */"):
            self._reply_status(handler)
        else:
            self._receive(handler, request)

    def _receive(self, handler: BaseHTTPRequestHandler, request: Request) -> None:
        first, size = request.headers["Content-Range"].removeprefix("bytes ").split("/")
        offset = int(first.split("-")[0])
        assert offset == len(self.received), "the upload must resume from the byte YouTube asked for"
        if self.keep is not None:
            self.received += request.body[: self.keep - offset]
            self.keep = None
            if self.drop_connection:
                handler.close_connection = True
                handler.connection.shutdown(2)
                return
            self._reply(handler, 503, {"error": {"code": 503, "message": "Backend Error", "errors": []}})
            return
        self.received += request.body
        self.complete = len(self.received) == int(size)
        self._reply_status(handler)

    def _reply_status(self, handler: BaseHTTPRequestHandler) -> None:
        if self.complete:
            self._reply(handler, 201, {"id": VIDEO_ID})
        elif self.received:
            self._reply(handler, 308, None, {"Range": f"bytes=0-{len(self.received) - 1}"})
        else:
            self._reply(handler, 308, None)

    @staticmethod
    def _reply(handler: BaseHTTPRequestHandler, status: int, body: dict | None, headers: dict | None = None) -> None:
        content = json.dumps(body).encode() if body is not None else b""
        handler.send_response(status)
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(content)))
        handler.end_headers()
        handler.wfile.write(content)


@pytest.fixture
def fake() -> Iterator[FakeYouTube]:
    fake = FakeYouTube()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            fake.handle(self)

        do_PUT = do_POST

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(fake: FakeYouTube) -> YouTube:
    return YouTube(requests.Session(), api_url=fake.url)


@pytest.fixture
def video(tmp_path: Path) -> Path:
    path = tmp_path / "match.mp4"
    path.write_bytes(os.urandom(3 * 1024 * 1024 + 123))
    return path


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited = []
    monkeypatch.setattr(youtube.time, "sleep", waited.append)
    return waited


def test_video_resource_is_private_until_its_publish_time():
    publish_at = datetime(2026, 12, 5, 18, tzinfo=ZoneInfo("America/Bogota"))
    resource = video_resource("POV de SirRex", "Ranked 2v2", publish_at)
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
    }


def test_start_upload_opens_a_resumable_session(fake, client):
    resource = video_resource("Título", "Descripción", datetime(2026, 12, 5, 23, tzinfo=UTC))

    assert client.start_upload(resource, 3_000_000_000) == fake.url + SESSION_PATH

    [request] = fake.requests
    assert request.query == {"uploadType": ["resumable"], "part": ["snippet,status"], "notifySubscribers": ["true"]}
    assert request.headers["Content-Type"] == "application/json; charset=UTF-8"
    assert request.headers["X-Upload-Content-Length"] == "3000000000"
    assert request.headers["X-Upload-Content-Type"] == "video/mp4"
    assert json.loads(request.body) == resource


def test_start_upload_raises_the_api_error_reason(fake, client):
    fake.failures.append((400, {"error": {"code": 400, "message": "Bad title", "errors": [{"reason": "invalidTitle"}]}}))

    with pytest.raises(YouTubeError) as raised:
        client.start_upload(video_resource("t", "d", datetime.now(UTC)), 1)

    assert (raised.value.status, raised.value.reason) == (400, "invalidTitle")
    assert str(raised.value) == "400 invalidTitle: Bad title"


def test_upload_sends_the_whole_video(fake, client, video, sleeps):
    assert client.upload(fake.url + SESSION_PATH, video) == VIDEO_ID

    assert fake.received == video.read_bytes()
    status, upload = fake.requests
    assert status.headers["Content-Range"] == f"bytes */{video.stat().st_size}"
    assert upload.headers["Content-Range"] == f"bytes 0-{video.stat().st_size - 1}/{video.stat().st_size}"
    assert upload.headers["Content-Length"] == str(video.stat().st_size)
    assert upload.headers["Content-Type"] == "video/mp4"
    assert sleeps == [0]


def test_upload_resumes_after_a_server_error(fake, client, video, sleeps):
    fake.keep = 1024 * 1024

    assert client.upload(fake.url + SESSION_PATH, video) == VIDEO_ID

    assert fake.received == video.read_bytes()
    resumed = fake.requests[-1]
    assert resumed.headers["Content-Range"].startswith(f"bytes {1024 * 1024}-")
    assert len(resumed.body) == video.stat().st_size - 1024 * 1024
    assert len(sleeps) == 3


def test_upload_resumes_after_a_dropped_connection(fake, client, video, sleeps):
    fake.keep = 2 * 1024 * 1024
    fake.drop_connection = True

    assert client.upload(fake.url + SESSION_PATH, video) == VIDEO_ID

    assert fake.received == video.read_bytes()


def test_upload_resumes_a_session_another_run_started(fake, client, video, sleeps):
    fake.received += video.read_bytes()[:500_000]

    assert client.upload(fake.url + SESSION_PATH, video) == VIDEO_ID

    assert fake.received == video.read_bytes()
    assert fake.requests[-1].headers["Content-Range"].startswith("bytes 500000-")


def test_upload_returns_the_video_of_a_finished_session_without_sending_it_again(fake, client, video, sleeps):
    fake.complete = True

    assert client.upload(fake.url + SESSION_PATH, video) == VIDEO_ID

    assert [request.headers["Content-Range"] for request in fake.requests] == [f"bytes */{video.stat().st_size}"]


def test_upload_raises_when_the_session_expired(fake, client, video, sleeps):
    fake.expired = True

    with pytest.raises(UploadSessionExpired):
        client.upload(fake.url + SESSION_PATH, video)


def test_upload_does_not_retry_a_client_error(fake, client, video, sleeps):
    fake.failures.append((403, {"error": {"code": 403, "message": "Quota", "errors": [{"reason": "quotaExceeded"}]}}))

    with pytest.raises(YouTubeError) as raised:
        client.upload(fake.url + SESSION_PATH, video)

    assert raised.value.reason == "quotaExceeded"
    assert len(fake.requests) == 1


def test_upload_gives_up_after_the_last_retry(fake, client, video, sleeps):
    fake.failures.extend([(503, {})] * (youtube.MAX_RETRIES + 1))

    with pytest.raises(UploadIncomplete):
        client.upload(fake.url + SESSION_PATH, video)

    assert len(fake.requests) == youtube.MAX_RETRIES + 1
    assert len(sleeps) == youtube.MAX_RETRIES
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
