"""Make the next video whose matches are all rendered: with shorts on, first the vertical short of each of its matches,
from its player's goals in that match, then the video itself: draw the boost HUD and an intro with the match's number
on each match, and the outro on the last one, join them, the best match first, and mark the video as edited. With
--shorts-only, make only the shorts of the next video waiting to be edited that has a match whose short isn't made
yet."""

import shutil
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import Error as BrowserError

from autohighlights_common.highlights import HighlightRepository
from autohighlights_common.jobs import (
    JobExit,
    check_writable,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import PLAYLISTS, Match, MatchFolder, MatchPlayer, Player, shown_players
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, probe
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import EditorJobSettings, EditorSettings
from autohighlights_common.videos import Video, VideoQueue, VideoStatus

from hud import BOOST_SUFFIX, hud_stream, read_boost_timeline
from media import EditFailed, Render, add_overlays, join
from overlays import OverlayRenderer, intro_query, page_query
from shorts import make_shorts

VIDEO_SUFFIX = ".mp4"
# Work files of a video being edited go in a folder of its own, <EDITS_DIR>/.partial/<video id>/.
PARTIAL_DIR_NAME = ".partial"


class MatchFailed(Exception):
    """A match of the video can't be edited, so the video needs another one instead of it. The message says why."""

    def __init__(self, match: Match, reason: Exception):
        super().__init__(f"Edit failed: {reason}")
        self.match = match


@contextmanager
def exit_on_browser_error() -> Iterator[None]:
    """Headless Chromium failing is not the match's fault: nothing is written to the DB, and it may work if tried
    again."""
    try:
        yield
    except BrowserError as error:
        exit_job(JobExit.TEMPORARY, f"Headless Chromium could not draw the overlays: {error}")


@contextmanager
def blaming(match: Match) -> Iterator[None]:
    """Raise MatchFailed for `match` if the block finds its files at fault."""
    try:
        yield
    except EditFailed as error:
        raise MatchFailed(match, error) from error
    except MediaError as error:
        exit_unless_match_fault(error)
        raise MatchFailed(match, error) from error


def find_renders(video: Video, renders_dir: Path) -> list[Render]:
    """The renders of the video's matches, in playing order, checked before any of the long work starts."""
    renders = []
    for match in video.matches:
        source = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
        if not source.is_file():
            exit_job(JobExit.SETUP, f"Rendered video not found: {source}. Check folders.renders in settings.toml, "
                                    f"or set match {match.id} back to 'downloaded' to render it again.")
        with blaming(match):
            if not match.players:
                raise EditFailed("The replay's players, which the intro needs, are not in the DB.")
            if match.playlist not in PLAYLISTS:
                raise EditFailed(f"The match's playlist, {match.playlist}, has no header for the intro: it must be one "
                                 f"of {', '.join(PLAYLISTS)}.")
            renders.append(Render(match, source, renders_dir / f"{match.ballchasing_id}{BOOST_SUFFIX}", probe(source)))
    check_same_format({f"match {render.match.id}": render.info for render in renders},
                      "Set the matches recorded with the wrong OBS settings back to 'downloaded' to render them again.")
    return renders


def check_same_format(renders: Mapping[str, VideoInfo], fix: str) -> None:
    """Exit, saying how to `fix` it, unless every render, by what the message calls it, has the same size and frame
    rate, without which they can't be joined. They only differ if OBS's settings changed from one to another."""
    formats = {name: f"{info.width}x{info.height} at {float(info.fps):g} fps" for name, info in renders.items()}
    if len(set(formats.values())) > 1:
        listed = ", ".join(f"{name} is {is_like}" for name, is_like in formats.items())
        exit_job(JobExit.SETUP, f"The renders of one video must have the same size and frame rate: {listed}. {fix}")


def check_free_space(folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed:
        exit_job(JobExit.SETUP, f"Only {free / 1024**3:.1f} GB free in {folder}. "
                                f"Editing this video needs {needed / 1024**3:.1f} GB.")


@contextmanager
def work_folder(edits_dir: Path, name: str) -> Iterator[Path]:
    """An empty folder for the work files of the video `name`, deleted once the block exits."""
    folder = edits_dir / PARTIAL_DIR_NAME / name
    # Cleared first: a killed run leaves its work files, and the video is edited again on the next run.
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def edit_match(render: Render, shown: Sequence[MatchPlayer], number: int, total: int, overlays: OverlayRenderer,
               work_dir: Path, settings: EditorSettings) -> Path:
    """Write the video's part with match `number` of `total` in `work_dir`, and return it. The intro and the HUD show the
    names of `shown`, the match's players in the same order. The boost timeline has the names the game shows."""
    players, info = render.match.players, render.info
    timeline = read_boost_timeline(render.boost, players, info.seconds, settings.min_demolished_seconds)
    frames_dir = work_dir / f"overlays_{number}"
    header = settings.texts.headers[render.match.playlist]
    intro = overlays.render("intro", intro_query(shown, number, total, header), info, frames_dir / "intro")
    outro = overlays.render("outro", [], info, frames_dir / "outro") if number == total else None
    hud = hud_stream(overlays.render_hud(page_query(shown), info), timeline, players, info)
    part = work_dir / f"part_{number}.mov"
    add_overlays(render.video, info, hud, intro, outro, part, settings)
    shutil.rmtree(frames_dir)
    return part


def edit(player: Player, renders: Sequence[Render], dest: Path, work_dir: Path,
         settings: EditorJobSettings) -> VideoInfo:
    """Write the whole video, which is about `player`, to `dest`, and return what it is like."""
    # The parts and the video joined from them take less than the renders. The HUD is never stored.
    check_free_space(work_dir, sum(render.video.stat().st_size for render in renders))
    parts = []
    with OverlayRenderer(settings.channel.language, settings.editor.texts) as overlays:
        for number, render in enumerate(renders, start=1):
            shown = shown_players(player, render.match.players, settings.scraper.listed_names)
            with blaming(render.match):
                parts.append(edit_match(render, shown, number, len(renders), overlays, work_dir, settings.editor))
    joined = work_dir / dest.name
    join(parts, joined, settings.editor)
    info = probe(joined)
    joined.replace(dest)
    return info


def main() -> None:
    arguments = parse_job_arguments(__doc__, shorts_only=True)
    settings = EditorJobSettings.from_env()
    renders_dir = Path(require_env("RENDERS_DIR"))
    edits_dir = Path(require_env("EDITS_DIR"))
    shorts_dir = Path(require_env("SHORTS_DIR")) if settings.shorts.enabled else None
    if arguments.shorts_only and shorts_dir is None:
        exit_job(JobExit.SETUP, "--shorts-only makes only shorts, and they are off. Set shorts.enabled = true in "
                                "settings.toml.")

    with exit_on_error(), exit_on_browser_error():
        if arguments.check:
            MatchRepository.check_connection()
            if shorts_dir:
                check_writable(shorts_dir, "folders.shorts")
            print("Ready:    the DB accepts the settings.")
            return
        queue = VideoQueue.SHORT if arguments.shorts_only else VideoQueue.EDIT
        with MatchRepository.from_env() as matches, matches.claim_next_video(queue) as video:
            if video is None:
                print("No videos waiting for their shorts." if arguments.shorts_only
                      else "No videos with every match rendered to edit.")
                return

            print(f"Video:    {video.label}")
            started = time.monotonic()
            failure = None
            try:
                renders = find_renders(video, renders_dir)
                if shorts_dir:
                    with HighlightRepository.from_env() as highlights:
                        make_shorts(video, renders, highlights, shorts_dir, settings)
                if not arguments.shorts_only:
                    edited, dest = make_video(video, renders, edits_dir, settings, matches)
            except MatchFailed as error:
                matches.mark_match_failed(error.match, str(error))
                failure = f"Match {error.match.ballchasing_id} marked as failed. {error}"
            except MediaError as error:
                exit_unless_match_fault(error)
                matches.mark_video_failed(video.id, f"Joining its matches failed: {error}")
                failure = f"Video {video.label} marked as failed. Joining its matches failed: {error}"

        if failure:
            sys.exit(failure)
        if not arguments.shorts_only:
            for number, render in enumerate(renders, start=1):
                print(f"Match {number}:  {render.match.ballchasing_id}, {render.info.seconds:.0f} s")
            print(f"Saved:    {dest} ({dest.stat().st_size:,} bytes)")
            print(f"Length:   {edited.seconds:.0f} s")
        print(f"Took:     {time.monotonic() - started:.0f} s")


def make_video(video: Video, renders: Sequence[Render], edits_dir: Path, settings: EditorJobSettings,
               matches: MatchRepository) -> tuple[VideoInfo, Path]:
    """Make the video from its renders in `edits_dir`, mark it as edited, and return what it is like and where it is."""
    dest = edits_dir / f"{video.id}{VIDEO_SUFFIX}"
    with work_folder(edits_dir, str(video.id)) as work_dir:
        edited = edit(video.player, renders, dest, work_dir, settings)
    matches.add_video_files(video.id, MatchFolder.EDITS, [dest.name])
    matches.update_video_status(video.id, VideoStatus.EDITED)
    return edited, dest


if __name__ == "__main__":
    main()
