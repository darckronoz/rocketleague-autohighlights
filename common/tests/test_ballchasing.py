from io import BytesIO

import pytest
import requests

from autohighlights_common.ballchasing import API_BASE_URL, TIMEOUT_SECONDS, download_file, gone, ping


class FakeSession:
    """Answers every GET with `status`, and records the requests."""

    def __init__(self, status: int):
        self.status = status
        self.requests: list[tuple[str, float]] = []

    def get(self, url: str, timeout: float, stream: bool = False) -> requests.Response:
        self.requests.append((url, timeout))
        response = requests.Response()
        response.status_code = self.status
        response.url = url
        response.raw = BytesIO(b"replay")
        return response


def test_ping_asks_ballchasing_whether_it_accepts_the_token():
    session = FakeSession(200)

    ping(session)

    assert session.requests == [(f"{API_BASE_URL}/", TIMEOUT_SECONDS)]


def test_ping_raises_when_ballchasing_refuses_the_token():
    with pytest.raises(requests.HTTPError) as raised:
        ping(FakeSession(401))

    assert raised.value.response.status_code == 401


def test_a_downloaded_file_only_appears_once_whole(tmp_path):
    download_file(FakeSession(200), "https://example/replay", tmp_path / "a.replay")

    assert [(path.name, path.read_bytes()) for path in tmp_path.iterdir()] == [("a.replay", b"replay")]


@pytest.mark.parametrize("status, is_gone", [(404, True), (410, True), (401, False), (429, False), (503, False)])
def test_a_download_that_fails_leaves_no_file_and_says_whether_the_replay_is_gone(tmp_path, status, is_gone):
    with pytest.raises(requests.HTTPError) as raised:
        download_file(FakeSession(status), "https://example/replay", tmp_path / "a.replay")

    assert gone(raised.value) == is_gone
    assert list(tmp_path.iterdir()) == []
