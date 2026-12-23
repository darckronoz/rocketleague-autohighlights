"""Upload videos and thumbnails with the YouTube Data API, and check how YouTube's processing of each video went.

Videos go up with the resumable upload protocol, which lets a later run continue an upload where it stopped:
https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
"""

import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO, Self

import requests
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

from autohighlights_common.settings import UploaderSettings

# videos.insert and thumbnails.set need the upload scope, and videos.list the read-only one. Nothing else on the
# channel can be changed.
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
SCOPES = (UPLOAD_SCOPE, READONLY_SCOPE)
TOKEN_URI = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com"

VIDEO_CONTENT_TYPE = "video/mp4"
THUMBNAIL_CONTENT_TYPE = "image/png"

# Connect and read timeouts. The read timeout also bounds each write of the video's bytes.
TIMEOUT_SECONDS = (30, 300)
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
# videos.list takes at most this many IDs per request.
MAX_LISTED_VIDEOS = 50
# The video's status.uploadStatus while YouTube processes it, once it is processed, and when YouTube no longer has it.
PROCESSING = "uploaded"
PROCESSED = "processed"
DELETED = "deleted"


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


@dataclass(frozen=True)
class VideoState:
    """A video's status.uploadStatus on YouTube: `uploaded` while YouTube processes it, then `processed`, or `failed`,
    `rejected` or `deleted`. `reason` is YouTube's failureReason or rejectionReason, when it gives one."""

    upload_status: str
    reason: str | None = None

    @property
    def processing(self) -> bool:
        return self.upload_status == PROCESSING

    @property
    def processed(self) -> bool:
        return self.upload_status == PROCESSED


def authorized_session(client_id: str, client_secret: str, refresh_token: str) -> AuthorizedSession:
    """A session that signs its requests as the channel owner, getting a new access token when needed."""
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=list(SCOPES),
    )
    return AuthorizedSession(credentials)


def check_sign_in(session: AuthorizedSession) -> None:
    """Get a new access token with the session's refresh token, which uses no API quota, and make sure the sign-in
    grants every scope the uploader needs. Raises RefreshError if Google refuses the sign-in or a scope is missing,
    and TransportError if Google can't be reached."""
    credentials = session.credentials
    credentials.refresh(Request())
    # Google lists the scopes it granted with the new token, if it lists any. google-auth only logs a warning when one
    # is missing.
    granted = credentials.granted_scopes or SCOPES
    missing = [scope for scope in SCOPES if scope not in granted]
    if missing:
        raise RefreshError(f"The sign-in lacks the scope {', '.join(missing)}")


def video_resource(title: str, description: str, publish_at: datetime, settings: UploaderSettings,
                   language: str) -> dict:
    """The video's metadata, in the channel's `language`. It stays private until YouTube publishes it at
    `publish_at`."""
    return {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": settings.category_id,
            "defaultLanguage": language,
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "selfDeclaredMadeForKids": settings.made_for_kids,
            "containsSyntheticMedia": settings.contains_synthetic_media,
            "license": settings.license,
            "embeddable": settings.embeddable,
        },
        # Left out, YouTube doesn't take the video as free of paid product placement.
        "paidProductPlacementDetails": {
            "hasPaidProductPlacement": settings.paid_product_placement,
        },
    }


class YouTube:
    def __init__(self, session: requests.Session, api_url: str = API_URL):
        self._session = session
        self._api_url = api_url

    def start_upload(self, resource: dict, size: int, notify_subscribers: bool) -> str:
        """Open an upload session for a video of `size` bytes with this metadata, and return the session's URI. YouTube
        tells the channel's subscribers about the video when it goes public if `notify_subscribers`."""
        response = self._session.post(
            f"{self._api_url}/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": ",".join(resource),
                    "notifySubscribers": "true" if notify_subscribers else "false"},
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

    def upload(self, session_uri: str, video: Path, retries: int) -> str:
        """Send the video to the session from where YouTube says it stopped, and return the video's ID.

        Server errors and dropped connections are retried up to `retries` times with exponential backoff, resuming
        each time.
        """
        size = video.stat().st_size
        failure = ""
        for retry in range(retries + 1):
            if retry:
                wait = random.uniform(0, 2**retry)
                print(f"Retrying: {failure} Retry {retry} of {retries} in {wait:.0f} s.", flush=True)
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
        raise UploadIncomplete(f"The upload did not finish after {retries} retries. {failure}")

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

    def video_states(self, video_ids: Sequence[str]) -> dict[str, VideoState]:
        """The state of each video. YouTube leaves out the videos it no longer has, which come back as deleted."""
        states = {}
        for start in range(0, len(video_ids), MAX_LISTED_VIDEOS):
            response = self._session.get(
                f"{self._api_url}/youtube/v3/videos",
                params={"part": "status", "id": ",".join(video_ids[start:start + MAX_LISTED_VIDEOS])},
                timeout=TIMEOUT_SECONDS,
            )
            if not response.ok:
                raise YouTubeError.from_response(response)
            for item in response.json().get("items", []):
                status = item["status"]
                reason = status.get("failureReason") or status.get("rejectionReason")
                states[item["id"]] = VideoState(status["uploadStatus"], reason)
        return {video_id: states.get(video_id, VideoState(DELETED)) for video_id in video_ids}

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
