"""A fake YouTube server, for the tests that upload: it keeps what it gets, and fails when told to."""

import json
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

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
    """The upload side of the YouTube Data API, as the resumable upload protocol describes it, and videos.list."""

    url: str = ""
    requests: list[Request] = field(default_factory=list)
    received: bytearray = field(default_factory=bytearray)
    complete: bool = False
    # How many upload sessions were opened. The video of each one after the first has an ID of its own.
    sessions: int = 0
    expired: bool = False
    # Responses to send instead of the normal one, in order, as (status, JSON body).
    failures: list[tuple[int, dict]] = field(default_factory=list)
    # Bytes of the next video upload to keep before failing it with a 503 or by dropping the connection.
    keep: int | None = None
    drop_connection: bool = False
    # The status part of each video on the channel, by ID, as videos.list returns it.
    videos: dict[str, dict] = field(default_factory=dict)

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        url = urlsplit(handler.path)
        body = handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
        request = Request(handler.command, url.path, parse_qs(url.query), dict(handler.headers), body)
        self.requests.append(request)
        if self.failures:
            self._reply(handler, *self.failures.pop(0))
        elif url.path == "/upload/youtube/v3/videos":
            self.received, self.complete = bytearray(), False
            self.sessions += 1
            self._reply(handler, 200, {}, {"Location": self.url + SESSION_PATH})
        elif url.path == "/upload/youtube/v3/thumbnails/set":
            self._reply(handler, 200, {"kind": "youtube#thumbnailSetResponse"})
        elif url.path == "/youtube/v3/videos":
            ids = request.query["id"][0].split(",")
            items = [{"id": video_id, "status": self.videos[video_id]} for video_id in ids if video_id in self.videos]
            self._reply(handler, 200, {"kind": "youtube#videoListResponse", "items": items})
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
            self._reply(handler, 201, {"id": VIDEO_ID if self.sessions < 2 else f"{VIDEO_ID}-{self.sessions}"})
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
