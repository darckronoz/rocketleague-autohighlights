"""A short's package, ready to upload by hand: its video, `metadata.json`, which says where it comes from and holds its
text for each platform, and `metadata.txt`, with that text to copy and paste.

The document is saved in the DB before the package is built, and both files are made from it as the DB gives it back,
so every run makes them the same, byte for byte. It holds no account IDs and no paths."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from autohighlights_common.highlights import Short, ShortSources
from autohighlights_common.settings import MetadataJobSettings

from short_writer import ShortFacts, ShortText

# The version of the document's format. A change to it that older readers can't take needs a new one. 2: a short is of
# one match, which `match` names, and the plays no longer name theirs.
FORMAT_VERSION = 2
METADATA_JSON = "metadata.json"
METADATA_TXT = "metadata.txt"


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackagePlayer(Part):
    # As the scraper's list names the player, else as the game showed it, without < > or #.
    name: str


class PackageMatch(Part):
    # The match's replay on ballchasing.com.
    ballchasing_id: UUID


class PackageVideo(Part):
    """The short's file in the package, as measured once it was made."""

    file: str
    width: int
    height: int
    fps: float
    duration_seconds: float
    size_bytes: int


class PackageGoal(Part):
    # Its number among the match's goals, from 1, and its frame in the replay.
    order: int
    replay_frame: int


class PackagePlay(Part):
    """A play of the short, from 1 in the order it plays: the goal of the match it shows, and where it starts, scores
    and ends in the match's render, in seconds from its start."""

    order: int
    goal: PackageGoal
    start_seconds: float
    goal_seconds: float
    end_seconds: float


class YouTubeText(Part):
    title: str
    # With the hashtags at its end.
    description: str
    hashtags: list[str]


class CaptionText(Part):
    # The title, the caption and the hashtags, as posted.
    caption: str
    hashtags: list[str]


class ShortPackage(Part):
    """metadata.json: the short, its match, the video the match was in when its text was written, or None if it was in
    none, the player who scored its goals, and its text."""

    # FORMAT_VERSION: a document of another version is refused.
    version: Literal[2]
    short_key: str
    match: PackageMatch
    video_id: int | None
    player: PackagePlayer
    language: str
    video: PackageVideo
    goals: int
    plays: list[PackagePlay]
    youtube: YouTubeText
    instagram: CaptionText
    tiktok: CaptionText


def build_package(short: Short, sources: ShortSources, facts: ShortFacts, text: ShortText,
                  settings: MetadataJobSettings) -> ShortPackage:
    """The document of a rendered short, which comes from `sources`, with `text` written from `facts`."""
    media, hashtags = short.media, settings.metadata.kinds[facts.playlist]
    return ShortPackage(
        version=FORMAT_VERSION,
        short_key=short.key,
        match=PackageMatch(ballchasing_id=sources.ballchasing_id),
        video_id=sources.video_id,
        player=PackagePlayer(name=facts.name),
        language=settings.channel.language,
        video=PackageVideo(file=short.video_path.rsplit("/", 1)[-1], width=media.width, height=media.height,
                           fps=media.fps, duration_seconds=media.duration_seconds, size_bytes=media.size_bytes),
        goals=facts.goals,
        plays=[PackagePlay(order=order, goal=PackageGoal(order=source.goal_order, replay_frame=source.replay_frame),
                           start_seconds=source.play.start_seconds, goal_seconds=source.play.goal_seconds,
                           end_seconds=source.play.end_seconds)
               for order, source in enumerate(sources.plays, start=1)],
        youtube=YouTubeText(title=text.title, description=text.youtube_description,
                            hashtags=hashtags.youtube_hashtags),
        instagram=CaptionText(caption=text.instagram_caption, hashtags=hashtags.instagram_hashtags),
        tiktok=CaptionText(caption=text.tiktok_caption, hashtags=hashtags.tiktok_hashtags),
    )


def package_files(package: ShortPackage) -> dict[str, bytes]:
    """The package's text files, by name: metadata.json, and metadata.txt with a heading per platform."""
    sections = [
        ("YouTube Shorts", f"Title:\n{package.youtube.title}\n\nDescription:\n{package.youtube.description}"),
        ("Instagram Reels", package.instagram.caption),
        ("TikTok", package.tiktok.caption),
    ]
    text = "\n\n\n".join(f"{heading}\n{'=' * len(heading)}\n\n{body}" for heading, body in sections)
    return {
        METADATA_JSON: f"{package.model_dump_json(indent=2)}\n".encode(),
        METADATA_TXT: f"{text}\n".encode(),
    }
