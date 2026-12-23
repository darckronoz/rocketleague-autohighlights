import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

import youtube
from fake_youtube import FakeYouTube
from youtube import YouTube


@pytest.fixture
def fake() -> Iterator[FakeYouTube]:
    fake = FakeYouTube()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            fake.handle(self)

        do_PUT = do_POST
        do_GET = do_POST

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
