"""Give the video of the oldest edited match without a title its thumbnail, YouTube title and description, which lets
the uploader take it."""

import functools
import shutil
import sys
import time
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from playwright.sync_api import Error as BrowserError

from autohighlights_common.jobs import JobExit, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import Match, MatchFolder, MatchPlayer, MatchRepository, MatchStatus
from autohighlights_common.media import MediaError, exit_unless_match_fault, probe
from autohighlights_common.settings import MetadataJobSettings

from errors import MetadataFailed
from framing import Crop
from llm import ask
from moment import POV_SUFFIX, RENDER_AGAIN, Moment, pick_moment, read_pov_timeline
from phrases import clean_name
from thumbnail import draw_thumbnail, extract_frame, trimmed_badge
from writer import AskLlm, Draft, VideoText, write_text

VIDEO_SUFFIX = ".mp4"
THUMBNAIL_SUFFIX = ".png"
# Work files of a match go in <THUMBNAILS_DIR>/.partial/<ballchasing_id>/.
PARTIAL_DIR_NAME = ".partial"


@dataclass(frozen=True)
class Metadata:
    name: str
    moment: Moment
    thumbnail: Path
    text: VideoText


@contextmanager
def exit_on_browser_error() -> Iterator[None]:
    """Headless Chromium failing is not the match's fault: nothing is written to the DB, and it may work if tried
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


def pov_name(players: Sequence[MatchPlayer]) -> str:
    name = next((player.name for player in players if player.pov), None)
    if name is None:
        raise MetadataFailed(f"It has no POV player in replay_players. {RENDER_AGAIN}")
    return clean_name(name)


def create(match: Match, render: Path, badge: Image.Image, used_titles: Collection[str], work_dir: Path,
           thumbnails_dir: Path, settings: MetadataJobSettings, ask_llm: AskLlm) -> Metadata:
    metadata = settings.metadata
    name = pov_name(match.players)
    # Written first: a name no title fits fails the match before any thumbnail is saved.
    text = write_text(match, name, used_titles, settings, ask_llm)
    video = probe(render)
    samples = read_pov_timeline(render.with_name(f"{match.ballchasing_id}{POV_SUFFIX}"), video.seconds)
    moment = pick_moment(samples, video.seconds, video.width / video.height, metadata.moment, Crop(metadata.zoom))
    frame, badge_file, partial = work_dir / "frame.png", work_dir / "badge.png", work_dir / "thumbnail.png"
    extract_frame(render, video, moment.seconds, moment.crop_top, metadata, frame)
    badge.save(badge_file)
    draw_thumbnail(frame, badge_file, name, settings.channel.language, metadata.thumbnail_width, partial)
    thumbnail = thumbnails_dir / f"{match.ballchasing_id}{THUMBNAIL_SUFFIX}"
    partial.replace(thumbnail)
    return Metadata(name, moment, thumbnail, text)


def describe(moment: Moment) -> str:
    minutes, seconds = divmod(moment.seconds, 60)
    return f"{int(minutes)}:{seconds:05.2f}, {'in the air' if moment.aerial else 'on the ground'}"


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = MetadataJobSettings.from_env()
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
        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.EDITED, without_title=True) as match:
            if match is None:
                print("No edited matches without a title.")
                return

            render = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
            if not render.is_file():
                exit_job(JobExit.SETUP, f"Rendered video not found: {render}. Check folders.renders in settings.toml, "
                                        f"or set match {match.id} back to 'downloaded' to render it again.")
            # Cleared first: a killed run leaves its work files, and the match is claimed again on the next run.
            work_dir = thumbnails_dir / PARTIAL_DIR_NAME / str(match.ballchasing_id)
            shutil.rmtree(work_dir, ignore_errors=True)
            work_dir.mkdir(parents=True)

            started = time.monotonic()
            try:
                result = create(match, render, badge, matches.video_titles(), work_dir, thumbnails_dir, settings,
                                ask_llm)
            except (MetadataFailed, MediaError) as error:
                if isinstance(error, MediaError):
                    exit_unless_match_fault(error)
                failure = f"Metadata failed: {error}"
                matches.mark_failed(match.id, failure)
            else:
                failure = None
                matches.add_files(match.id, MatchFolder.THUMBNAILS, [result.thumbnail.name])
                matches.set_metadata(match.id, result.text.title, result.text.description, result.text.warning)
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

        if failure:
            sys.exit(f"Match {match.ballchasing_id} marked as failed. {failure}")
        print(f"Match:     {match.ballchasing_id}")
        print(f"POV:       {result.name}")
        print(f"Moment:    {describe(result.moment)}")
        print(f"Thumbnail: {result.thumbnail}")
        print(f"Title:     {result.text.title}")
        print(f"Description:\n{result.text.description}")
        if result.text.warning:
            print(f"Warning:   {result.text.warning}")
        print(f"Took:      {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
