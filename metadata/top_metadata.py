"""Give the edited video of the "Top 20 goals" in progress its YouTube title, description and thumbnail. The texts come
from the settings, never from the LLM, and the thumbnail shows its best goal just before the ball goes in.

It never picks a top or changes its goals or its video: the renderer and the editor do."""

import shutil
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from autohighlights_common.jobs import (
    JobExit,
    check_writable,
    counted,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import Account
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, probe
from autohighlights_common.settings import (
    MAX_DESCRIPTION_BYTES,
    MAX_TITLE_LENGTH,
    MIN_CHAPTERS,
    MetadataJobSettings,
    TopMetadataSettings,
    fill,
)
from autohighlights_common.tops import ClipView, Top, TopClip, TopRepository, scorer_name

from chapters import MIN_CHAPTER_SECONDS, chapters
from create_metadata import PARTIAL_DIR_NAME, THUMBNAIL_SUFFIX, exit_on_browser_error, load_badge
from errors import MetadataFailed
from framing import Crop
from match_list import timestamp
from phrases import plain_name
from thumbnail import draw_page, extract_frame

# YouTube refuses bigger thumbnails.
MAX_THUMBNAIL_BYTES = 2_000_000
# A thumbnail too big is drawn again this much narrower, down to the narrowest YouTube takes. At 16:9, its height stays
# a whole number.
WIDTH_STEP = 64
MIN_WIDTH = 640
# The replay has none of the game's HUD, so the whole frame shows.
WHOLE_FRAME = Crop(1)


@dataclass(frozen=True)
class TopText:
    """`joined` are the places of the goals that share a chapter, for each chapter that has several."""

    title: str
    description: str
    chapters: int
    joined: tuple[tuple[int, ...], ...]


def goals_end(top: Top, clips: Mapping[ClipView, TopClip]) -> float:
    """When the best goal, the last one to play, ends in the edited top's video, in seconds, from what it shows of its
    `clips`. The end card comes after, and isn't counted as part of the goal."""
    return top.goals[0].start_seconds + sum(clip.stop_to_end - clip.start_to_end for clip in clips.values())


def write_text(top: Top, end: float, texts: TopMetadataSettings, listed_names: Mapping[Account, str]) -> TopText:
    """The title and description of the edited top, whose last goal ends at `end`, in seconds. Raises MetadataFailed if
    YouTube wouldn't take them."""
    goals = sorted(enumerate(top.goals, start=1), key=lambda placed: placed[1].start_seconds)
    title = texts.filled_title(top.number, len(goals))
    grouped = [goals[chapter.first:chapter.last + 1]
               for chapter in chapters([goal.start_seconds for _, goal in goals], end)]
    description = texts.description(top.number, [
        (timestamp(group[0][1].start_seconds),
         [(place, plain_name(scorer_name(goal, listed_names))) for place, goal in group]) for group in grouped])
    if len(title) > MAX_TITLE_LENGTH:
        raise MetadataFailed(f"The title is longer than YouTube's {MAX_TITLE_LENGTH} characters: {title!r}. Shorten "
                             "metadata.top.title in settings.toml.")
    if (size := len(description.encode())) > MAX_DESCRIPTION_BYTES:
        raise MetadataFailed(f"The description takes {size:,} bytes, more than YouTube's {MAX_DESCRIPTION_BYTES:,}. "
                             "Shorten the texts of metadata.top in settings.toml.")
    joined = tuple(tuple(place for place, _ in group) for group in grouped if len(group) > 1)
    return TopText(title, description, len(grouped), joined)


def frame_seconds(clip: TopClip, info: VideoInfo, before: float) -> float:
    """When the thumbnail's frame is in the clip's video: `before` seconds before the goal, and never before the part
    of the clip to show."""
    return info.seconds + max(clip.goal_to_end - before, clip.start_to_end)


def make_thumbnail(top: Top, clip: TopClip, replay: Path, badge: Image.Image, work_dir: Path,
                   settings: MetadataJobSettings) -> Path:
    """Draw the top's thumbnail over a frame of `replay`, the video of `clip`, in `work_dir`, small enough for
    YouTube."""
    metadata, texts = settings.metadata, settings.metadata.top
    info = probe(replay)
    frame, badge_file, out = work_dir / "frame.png", work_dir / "badge.png", work_dir / "thumbnail.png"
    extract_frame(replay, info, frame_seconds(clip, info, texts.thumbnail_seconds_before), WHOLE_FRAME, 0.0, metadata,
                  frame)
    badge.save(badge_file)
    shown = {name: fill(text, goals=len(top.goals), number=top.number)
             for name, text in (("top", texts.thumbnail_top), ("title", texts.thumbnail_title),
                                ("number", texts.thumbnail_number))}
    for width in range(metadata.thumbnail_width, MIN_WIDTH - 1, -WIDTH_STEP):
        draw_page("top_thumbnail", frame, badge_file, shown, settings.channel.language, width, out)
        if out.stat().st_size <= MAX_THUMBNAIL_BYTES:
            return out
    raise MetadataFailed(f"The thumbnail takes more than YouTube's {MAX_THUMBNAIL_BYTES:,} bytes at any size.")


def not_ready(top: Top | None, clips: Mapping[ClipView, TopClip], thumbnails_dir: Path) -> str | None:
    """Why there is no top to give its metadata now, or None if there is one. `clips` are those of its best goal."""
    if top is None:
        return "No top is in progress."
    if not top.complete:
        return f"Top {top.number} waits for {counted(top.missing, 'more goal')}."
    if not top.edited:
        return f"Top {top.number} waits for its video: --job top_edit makes it."
    if top.thumbnail and (thumbnails_dir / top.thumbnail).is_file():
        return (f"Top {top.number} already has its title, description and thumbnail: {thumbnails_dir / top.thumbnail}. "
                "To make them again, delete the file.")
    if len(clips) < len(ClipView):
        return f"Top {top.number} waits for the clips of its best goal: --job top_record records them."
    return None


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = MetadataJobSettings.from_env()
    renders_dir = Path(require_env("RENDERS_DIR"))
    thumbnails_dir = Path(require_env("THUMBNAILS_DIR"))
    assets_dir = Path(require_env("ASSETS_DIR"))

    with exit_on_error(), exit_on_browser_error():
        badge = load_badge(assets_dir / settings.metadata.badge)
        if check:
            TopRepository.check_connection()
            check_writable(thumbnails_dir, "folders.thumbnails")
            print(f"Ready:     the DB accepts the settings, and {settings.metadata.badge} is a valid badge.")
            return
        with TopRepository.from_env() as tops:
            top = tops.unfinished_top()
            clips = {view: clip for (event_id, view), clip in tops.clips(top.id).items()
                     if event_id == top.goals[0].event.id} if top and top.goals else {}
            if reason := not_ready(top, clips, thumbnails_dir):
                print(reason)
                return
            clip = clips[ClipView.REPLAY]
            replay = renders_dir / clip.video
            if not replay.is_file():
                exit_job(JobExit.SETUP, f"The replay of goal #1 was not found: {replay}. Check folders.renders in "
                                        "settings.toml. If the file is gone, run --job top_record to record it again.")

            started = time.monotonic()
            thumbnail = thumbnails_dir / f"top-{top.id}{THUMBNAIL_SUFFIX}"
            # Cleared first, as a killed run leaves its work files.
            work_dir = thumbnails_dir / PARTIAL_DIR_NAME / thumbnail.stem
            shutil.rmtree(work_dir, ignore_errors=True)
            work_dir.mkdir(parents=True)
            try:
                text = write_text(top, goals_end(top, clips), settings.metadata.top, settings.scraper.listed_names)
                make_thumbnail(top, clip, replay, badge, work_dir, settings).replace(thumbnail)
            except (MetadataFailed, MediaError) as error:
                if isinstance(error, MediaError):
                    exit_unless_match_fault(error)
                sys.exit(f"The metadata of top {top.number} failed: {error}")
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            tops.set_metadata(top.id, text.title, text.description, thumbnail.name)

    print(f"Top:       {top.number}")
    print(f"Thumbnail: {thumbnail} ({thumbnail.stat().st_size:,} bytes)")
    print(f"Title:     {text.title}")
    print(f"Description:\n{text.description}")
    print(f"Chapters:  {text.chapters}")
    for places in text.joined:
        print(f"Joined:    {', '.join(f'#{place}' for place in places)} share a chapter: YouTube's last at least "
              f"{MIN_CHAPTER_SECONDS} s.")
    if text.chapters < MIN_CHAPTERS:
        print(f"Warning:   YouTube will show no chapters: it needs at least {MIN_CHAPTERS}.")
    print(f"Took:      {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
