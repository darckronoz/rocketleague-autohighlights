"""The videos the pipeline makes, each one of several matches of one player, as the `videos` table stores them."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from autohighlights_common.matches import Match, Player, SavedReplay


class VideoStatus(StrEnum):
    # Its matches are being downloaded and rendered, or wait for the editor once they all are.
    ASSEMBLING = "assembling"
    # One of its matches failed. The scraper gives it another one, or lets its matches go.
    INCOMPLETE = "incomplete"
    # A render needs someone at the PC. It goes back to assembling once the user says it can go on.
    WAITING_FOR_USER = "waiting_for_user"
    EDITED = "edited"
    UPLOADED = "uploaded"
    CLEANED = "cleaned"
    FAILED = "failed"


class VideoQueue(StrEnum):
    """What a video waits for."""

    # The editor: every match is rendered.
    EDIT = "edit"
    # The editor's shorts-only mode: it waits for the editor, and the short of one of its matches isn't picked yet or
    # waits to be rendered.
    SHORT = "short"
    # The metadata job: it is edited, without a title yet.
    METADATA = "metadata"
    # The uploader: it has a title, and YouTube doesn't have the video or its thumbnail yet.
    UPLOAD = "upload"
    # The cleaner: YouTube processed it, so its files are not needed.
    CLEAN = "clean"
    # The cleaner too: it failed, and its files are still recorded.
    CLEAN_FAILED = "clean_failed"


@dataclass(frozen=True)
class VideoRef:
    """A video's ID and the player it is about."""

    id: int
    player: Player

    @property
    def label(self) -> str:
        """What the logs call it."""
        return f"{self.id} ({self.player.name.strip() or self.player.platform_id})"


@dataclass(frozen=True)
class Video(VideoRef):
    # In the order they play: see `best_first`.
    matches: tuple[Match, ...]


@dataclass(frozen=True)
class IncompleteVideo(VideoRef):
    """A video that lost a match, and the matches it still has."""

    replays: tuple[SavedReplay, ...]


@dataclass(frozen=True)
class WaitingVideo(VideoRef):
    """A video waiting for the user, and why."""

    reason: str


@dataclass(frozen=True)
class PendingUpload(VideoRef):
    """An edited video with a title and description, and how far its upload got.

    `publish_at` and `session_uri` are set once an upload session starts. `youtube_id` is set once YouTube has the
    video.
    """

    title: str
    description: str
    publish_at: datetime | None = None
    session_uri: str | None = None
    youtube_id: str | None = None


@dataclass(frozen=True)
class ProcessingUpload(VideoRef):
    """An edited video that YouTube has, with its thumbnail, waiting for YouTube to finish processing it."""

    youtube_id: str


@dataclass(frozen=True)
class VideoProgress(VideoRef):
    """What the jobs have written about a video: each run of a job that takes it changes at least one of these, unless
    it failed without touching the video."""

    status: VideoStatus
    titled: bool = False
    thumbnail_set: bool = False
    error: str | None = None
    warning: str | None = None

    @property
    def render_attempts(self) -> int:
        """Only matches are rendered."""
        return 0

    @property
    def failed(self) -> bool:
        """Whether it failed, or can't go on without the match it lost."""
        return self.status in (VideoStatus.FAILED, VideoStatus.INCOMPLETE)


def best_first(matches: Iterable[Match]) -> tuple[Match, ...]:
    """The matches in the order they play in the video: those its player won first, then by their points, then by their
    goals. The first one gives the video its title, description and thumbnail."""

    def merit(match: Match) -> tuple[bool, int, int]:
        stats = match.player_stats
        return match.won, stats.score if stats else 0, stats.goals if stats else 0

    return tuple(sorted(matches, key=merit, reverse=True))
