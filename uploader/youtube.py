"""Upload videos and thumbnails with the YouTube Data API.

Videos go up with the resumable upload protocol, which lets a later run continue an upload where it stopped:
https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
"""

import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO, Self

import requests
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

# Enough for videos.insert and thumbnails.set, and nothing else on the channel.
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
TOKEN_URI = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com"

VIDEO_CONTENT_TYPE = "video/mp4"
THUMBNAIL_CONTENT_TYPE = "image/png"
GAMING_CATEGORY_ID = "20"
LANGUAGE = "es"

# Connect and read timeouts. The read timeout also bounds each write of the video's bytes.
TIMEOUT_SECONDS = (30, 300)
MAX_RETRIES = 10
RETRIABLE_STATUSES = {
    HTTPStatus.INTERNAL_SERVER_ERROR,
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
}
RETRIABLE_ERRORS = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)
# YouTube's "308 Resume Incomplete": the session has part of the video.
RESUME_INCOMPLETE = HTTPStatus.PERMANENT_REDIRECT
GB = 1024**3


class YouTubeError(Exception):
    """An error response from the YouTube Data API. `reason` is the API's reason, such as `quotaExceeded`."""

    def __init__(self, status: int, reason: str, message: str):
        super().__init__(f"{status} {reason}: {message}" if reason else f"{status}: {message}")
        self.status = status
        self.reason = reason

    @classmethod
    def from_response(cls, response: requests.Response) -> Self:
        try:
            error = response.json()["error"]
            return cls(response.status_code, error["errors"][0]["reason"], error["message"])
        except (ValueError, LookupError, TypeError):
            return cls(response.status_code, "", response.text.strip() or response.reason)


class UploadSessionExpired(Exception):
    """YouTube no longer knows the upload session. The upload has to start again with a new one."""


class UploadIncomplete(Exception):
    """The upload kept failing. YouTube keeps what it received, so a later run can resume it."""


@dataclass(frozen=True)
class UploadStatus:
    # Bytes of the video YouTube has. Only meaningful while `video_id` is None.
    received: int
    # Set once the upload is complete.
    video_id: str | None = None
    # Seconds YouTube asks to wait before sending more.
    retry_after: int = 0


def authorized_session(client_id: str, client_secret: str, refresh_token: str) -> AuthorizedSession:
    """A session that signs its requests as the channel owner, getting a new access token when needed."""
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=[UPLOAD_SCOPE],
    )
    return AuthorizedSession(credentials)


def video_resource(title: str, description: str, publish_at: datetime) -> dict:
    """The video's metadata. It stays private until YouTube publishes it at `publish_at`."""
    return {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": GAMING_CATEGORY_ID,
            "defaultLanguage": LANGUAGE,
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
            "license": "youtube",
            "embeddable": True,
        },
    }


class YouTube:
    def __init__(self, session: requests.Session, api_url: str = API_URL):
        self._session = session
        self._api_url = api_url

    def start_upload(self, resource: dict, size: int) -> str:
        """Open an upload session for a video of `size` bytes with this metadata, and return the session's URI."""
        response = self._session.post(
            f"{self._api_url}/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": ",".join(resource), "notifySubscribers": "true"},
            json=resource,
            headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": VIDEO_CONTENT_TYPE,
            },
            timeout=TIMEOUT_SECONDS,
        )
        if not response.ok:
            raise YouTubeError.from_response(response)
        return response.headers["Location"]

    def upload_status(self, session_uri: str, size: int) -> UploadStatus:
        """How much of the video the session has, or the video's ID if the upload is complete."""
        response = self._session.put(
            session_uri,
            headers={"Content-Range": f"bytes */{size}"},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        return _upload_status(response)

    def upload(self, session_uri: str, video: Path) -> str:
        """Send the video to the session from where YouTube says it stopped, and return the video's ID.

        Server errors and dropped connections are retried with exponential backoff, resuming each time.
        """
        size = video.stat().st_size
        failure = ""
        for retry in range(MAX_RETRIES + 1):
            if retry:
                wait = random.uniform(0, 2**retry)
                print(f"Retrying: {failure} Retry {retry} of {MAX_RETRIES} in {wait:.0f} s.", flush=True)
                time.sleep(wait)
            try:
                status = self.upload_status(session_uri, size)
                if status.video_id is None:
                    time.sleep(status.retry_after)
                    status = self._send(session_uri, video, status.received, size)
                if status.video_id is not None:
                    return status.video_id
                failure = f"YouTube has {status.received:,} of {size:,} bytes after the upload."
            except YouTubeError as error:
                if error.status not in RETRIABLE_STATUSES:
                    raise
                failure = str(error)
            except RETRIABLE_ERRORS as error:
                failure = str(error)
        raise UploadIncomplete(f"The upload did not finish after {MAX_RETRIES} retries. {failure}")

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        response = self._session.post(
            f"{self._api_url}/upload/youtube/v3/thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            data=image.read_bytes(),
            headers={"Content-Type": THUMBNAIL_CONTENT_TYPE},
            timeout=TIMEOUT_SECONDS,
        )
        if not response.ok:
            raise YouTubeError.from_response(response)

    def _send(self, session_uri: str, video: Path, offset: int, size: int) -> UploadStatus:
        with video.open("rb") as file:
            file.seek(offset)
            response = self._session.put(
                session_uri,
                data=_ProgressReader(file, offset, size),
                headers={"Content-Type": VIDEO_CONTENT_TYPE, "Content-Range": f"bytes {offset}-{size - 1}/{size}"},
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        return _upload_status(response)


def _upload_status(response: requests.Response) -> UploadStatus:
    if response.status_code == RESUME_INCOMPLETE:
        # "bytes=0-999999" means the first 1,000,000 bytes arrived. There is no Range before the first byte.
        received = response.headers.get("Range")
        # Retry-After can also be an HTTP date, which is not worth parsing for this rare case.
        retry_after = response.headers.get("Retry-After", "")
        return UploadStatus(
            received=int(received.rsplit("-", 1)[1]) + 1 if received else 0,
            retry_after=int(retry_after) if retry_after.isdigit() else 0,
        )
    if response.status_code in (HTTPStatus.OK, HTTPStatus.CREATED):
        return UploadStatus(received=0, video_id=response.json()["id"])
    if response.status_code == HTTPStatus.NOT_FOUND:
        raise UploadSessionExpired("The YouTube upload session expired.")
    raise YouTubeError.from_response(response)


class _ProgressReader:
    """The rest of an open file as a request body, printing every tenth of the whole file that is read."""

    def __init__(self, file: BinaryIO, offset: int, size: int):
        self._file = file
        self._length = size - offset
        self._read = offset
        self._size = size
        self._tenths = offset * 10 // size

    def __len__(self) -> int:
        return self._length

    def read(self, amount: int = -1) -> bytes:
        chunk = self._file.read(amount)
        self._read += len(chunk)
        tenths = self._read * 10 // self._size
        if tenths > self._tenths:
            self._tenths = tenths
            print(f"Sent:     {tenths * 10}% ({self._read / GB:.2f} of {self._size / GB:.2f} GB)", flush=True)
        return chunk
