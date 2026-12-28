"""Give the next edited video without a title its YouTube title, description and thumbnail, which lets the uploader
take it. The title is about its first match, the best one, and the description lists every match. With --shorts-only, give the oldest rendered short instead its text for
YouTube Shorts, Instagram Reels and TikTok, and its package ready to upload by hand."""

import functools
import shutil
import sys
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from PIL import Image
from playwright.sync_api import Error as BrowserError

from autohighlights_common.jobs import JobExit, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import Account, Match, MatchFolder, pov_shown_name
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, probe
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import MetadataJobSettings, MetadataSettings
from autohighlights_common.videos import Video, VideoQueue

from errors import MetadataFailed
from framing import Crop
from llm import ask
from moment import POV_SUFFIX, Moment, pick_moment, read_pov_timeline
from phrases import clean_name
from shorts import run_shorts_only
from thumbnail import draw_thumbnail, extract_frame, trimmed_badge
from writer import AskLlm, Draft, VideoText, write_text

VIDEO_SUFFIX = ".mp4"
THUMBNAIL_SUFFIX = ".png"
# Work files of a video go in <THUMBNAILS_DIR>/.partial/<video id>/.
PARTIAL_DIR_NAME = ".partial"


@dataclass(frozen=True)
class Shot:
    """Where the thumbnail's frame comes from."""

    match: Match
    render: Path
    info: VideoInfo
    moment: Moment


@dataclass(frozen=True)
class Metadata:
    name: str
    shot: Shot
    thumbnail: Path
    text: VideoText


@contextmanager
def exit_on_browser_error() -> Iterator[None]:
    """Headless Chromium failing is not the video's fault: nothing is written to the DB, and it may work if tried
    again."""
    try:
        yield
    except BrowserError as error:
        exit_job(JobExit.TEMPORARY, f"Headless Chromium could not draw the thumbnail: {error}")


def load_badge(path: Path) -> Image.Image:
    if not path.is_file():
        exit_job(JobExit.SETUP, f"Badge not found: {path}. Put {path.name} in folders.assets, or set metadata.badge to "
                                "the badge's file name there, in settings.toml (see metadata/README.md).")
    try:
        return trimmed_badge(path)
    except ValueError as error:
        exit_job(JobExit.SETUP, f"Invalid badge: {error}")


def pov_name(video: Video, listed_names: Mapping[Account, str]) -> str:
    """The name the video's text and thumbnail give its player, as of its first match."""
    return clean_name(pov_shown_name(video.player, video.matches[0].players, listed_names))


def find_render(video: Video, match: Match, renders_dir: Path) -> Path:
    render = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
    if not render.is_file():
        exit_job(JobExit.SETUP, f"Rendered video not found: {render}. Check folders.renders in settings.toml. To render "
                                f"it again, set match {match.id} back to 'downloaded' and video {video.id} back to "
                                "'assembling'.")
    return render


def probe_renders(video: Video, renders_dir: Path) -> list[tuple[Path, VideoInfo]]:
    """Each of the video's renders, in the order its matches play, with what it is. Raises MediaError if one can't be
    read."""
    renders = [find_render(video, match, renders_dir) for match in video.matches]
    return [(render, probe(render)) for render in renders]


def find_shot(video: Video, renders: Sequence[tuple[Path, VideoInfo]], settings: MetadataSettings) -> Shot:
    """The thumbnail's moment, from the first of the video's matches that has one."""
    problems = []
    for match, (render, info) in zip(video.matches, renders, strict=True):
        try:
            samples = read_pov_timeline(render.with_name(f"{match.ballchasing_id}{POV_SUFFIX}"), info.seconds)
            moment = pick_moment(samples, info.seconds, info.width / info.height, settings.moment, Crop(settings.zoom))
            return Shot(match, render, info, moment)
        except MetadataFailed as error:
            problems.append(f"match {match.ballchasing_id}: {error}")
    raise MetadataFailed(f"No match has a moment for the thumbnail. {' '.join(problems)}")


def create(video: Video, renders_dir: Path, badge: Image.Image, used_titles: Collection[str], work_dir: Path,
           thumbnails_dir: Path, settings: MetadataJobSettings, ask_llm: AskLlm) -> Metadata:
    metadata = settings.metadata
    name = pov_name(video, settings.scraper.listed_names)
    renders = probe_renders(video, renders_dir)
    shot = find_shot(video, renders, metadata)
    # The editor joins the renders whole, one after the other.
    starts = list(accumulate((info.seconds for _, info in renders[:-1]), initial=0))
    # Written before the thumbnail is saved: a name no title fits fails the video without leaving a file behind.
    text = write_text(video, name, starts, used_titles, settings, ask_llm)
    frame, badge_file, partial = work_dir / "frame.png", work_dir / "badge.png", work_dir / "thumbnail.png"
    extract_frame(shot.render, shot.info, shot.moment.seconds, Crop(metadata.zoom), shot.moment.crop_top, metadata,
                  frame)
    badge.save(badge_file)
    draw_thumbnail(frame, badge_file, name, settings.channel.language, metadata.thumbnail_width, partial)
    thumbnail = thumbnails_dir / f"{video.id}{THUMBNAIL_SUFFIX}"
    partial.replace(thumbnail)
    return Metadata(name, shot, thumbnail, text)


def describe(moment: Moment) -> str:
    minutes, seconds = divmod(moment.seconds, 60)
    return f"{int(minutes)}:{seconds:05.2f}, {'in the air' if moment.aerial else 'on the ground'}"


def main() -> None:
    arguments = parse_job_arguments(__doc__, shorts_only=True)
    check = arguments.check
    settings = MetadataJobSettings.from_env()
    if arguments.shorts_only:
        run_shorts_only(settings, check)
        return
    renders_dir = Path(require_env("RENDERS_DIR"))
    thumbnails_dir = Path(require_env("THUMBNAILS_DIR"))
    assets_dir = Path(require_env("ASSETS_DIR"))
    ask_llm = functools.partial(ask, require_env("LLM_URL"), settings.metadata.llm.model, answer=Draft)

    with exit_on_error(), exit_on_browser_error():
        badge = load_badge(assets_dir / settings.metadata.badge)
        if check:
            MatchRepository.check_connection()
            print(f"Ready:     the DB accepts the settings, and {settings.metadata.badge} is a valid badge.")
            return
        with MatchRepository.from_env() as matches, matches.claim_next_video(VideoQueue.METADATA) as video:
            if video is None:
                print("No edited videos without a title.")
                return

            # Cleared first: a killed run leaves its work files, and the video is claimed again on the next run.
            work_dir = thumbnails_dir / PARTIAL_DIR_NAME / str(video.id)
            shutil.rmtree(work_dir, ignore_errors=True)
            work_dir.mkdir(parents=True)

            started = time.monotonic()
            try:
                result = create(video, renders_dir, badge, matches.video_titles(video.player), work_dir,
                                thumbnails_dir, settings, ask_llm)
            except (MetadataFailed, MediaError) as error:
                if isinstance(error, MediaError):
                    exit_unless_match_fault(error)
                failure = f"Metadata failed: {error}"
                matches.mark_video_failed(video.id, failure)
            else:
                failure = None
                matches.add_video_files(video.id, MatchFolder.THUMBNAILS, [result.thumbnail.name])
                matches.set_metadata(video.id, result.text.title, result.text.description, result.text.warning)
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

        if failure:
            sys.exit(f"Video {video.label} marked as failed. {failure}")
        print(f"Video:     {video.label}")
        print(f"POV:       {result.name}")
        print(f"Moment:    {describe(result.shot.moment)}, in match {video.matches.index(result.shot.match) + 1}")
        print(f"Thumbnail: {result.thumbnail}")
        print(f"Title:     {result.text.title}")
        print(f"Description:\n{result.text.description}")
        if result.text.warning:
            print(f"Warning:   {result.text.warning}")
        print(f"Took:      {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
