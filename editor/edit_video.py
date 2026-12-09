"""Draw the boost HUD, the intro and the outro on the rendered video of the oldest rendered match, and mark the match
as edited."""

import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Error as BrowserError

from autohighlights_common.jobs import JobExit, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import Match, MatchFolder, MatchRepository, MatchStatus
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, probe
from autohighlights_common.settings import EditorJobSettings

from hud import BOOST_SUFFIX, hud_stream, read_boost_timeline
from media import EditFailed, add_overlays
from overlays import OverlayRenderer, page_query

VIDEO_SUFFIX = ".mp4"
# Work files of a match being edited go in <EDITS_DIR>/.partial/<ballchasing_id>/.
PARTIAL_DIR_NAME = ".partial"


@dataclass(frozen=True)
class Edit:
    video: Path
    rendered: VideoInfo
    edited: VideoInfo


@contextmanager
def exit_on_browser_error() -> Iterator[None]:
    """Headless Chromium failing is not the match's fault: nothing is written to the DB, and it may work if tried
    again."""
    try:
        yield
    except BrowserError as error:
        exit_job(JobExit.TEMPORARY, f"Headless Chromium could not draw the overlays: {error}")


def check_free_space(folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed:
        exit_job(JobExit.SETUP, f"Only {free / 1024**3:.1f} GB free in {folder}. "
                                f"Editing this match needs {needed / 1024**3:.1f} GB.")


def edit(match: Match, source: Path, boost: Path, edits_dir: Path, work_dir: Path, settings: EditorJobSettings) -> Edit:
    if not match.players:
        raise EditFailed("It was rendered before the renderer stored the replay's players, which the intro needs. "
                         "Set it back to 'ready' to download and render it again.")
    # The overlay frames and the edited video together take less than the rendered video. The HUD is never stored.
    check_free_space(edits_dir, source.stat().st_size)
    rendered = probe(source)
    timeline = read_boost_timeline(boost, match.players, rendered.seconds, settings.editor.min_demolished_seconds)
    with OverlayRenderer(settings.channel.language, settings.editor.texts) as overlays:
        intro = overlays.render("intro", page_query(match.players), rendered, work_dir / "intro")
        outro = overlays.render("outro", [], rendered, work_dir / "outro")
        sprites = overlays.render_hud(page_query(match.players), rendered)
    partial = work_dir / source.name
    hud = hud_stream(sprites, timeline, match.players, rendered)
    add_overlays(source, rendered, hud, intro, outro, partial, settings.editor)
    edited = probe(partial)
    video = edits_dir / source.name
    partial.replace(video)
    return Edit(video, rendered, edited)


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = EditorJobSettings.from_env()
    renders_dir = Path(require_env("RENDERS_DIR"))
    edits_dir = Path(require_env("EDITS_DIR"))

    with exit_on_error(), exit_on_browser_error():
        if check:
            MatchRepository.check_connection()
            print("Ready:    the DB accepts the settings.")
            return
        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.RENDERED) as match:
            if match is None:
                print("No rendered matches to edit.")
                return

            source = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
            boost = renders_dir / f"{match.ballchasing_id}{BOOST_SUFFIX}"
            if not source.is_file():
                exit_job(JobExit.SETUP, f"Rendered video not found: {source}. Check folders.renders in settings.toml, "
                                        f"or set match {match.id} back to 'downloaded' to render it again.")
            # Cleared first: a killed run leaves its work files, and the match is claimed again on the next run.
            work_dir = edits_dir / PARTIAL_DIR_NAME / str(match.ballchasing_id)
            shutil.rmtree(work_dir, ignore_errors=True)
            work_dir.mkdir(parents=True)

            started = time.monotonic()
            try:
                result = edit(match, source, boost, edits_dir, work_dir, settings)
            except (EditFailed, MediaError) as error:
                if isinstance(error, MediaError):
                    exit_unless_match_fault(error)
                failure = f"Edit failed: {error}"
                matches.mark_failed(match.id, failure)
            else:
                failure = None
                matches.add_files(match.id, MatchFolder.EDITS, [result.video.name])
                matches.update_status(match.id, MatchStatus.EDITED)
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

        if failure:
            sys.exit(f"Match {match.ballchasing_id} marked as failed. {failure}")
        pov = next((player.name for player in match.players if player.pov), "unknown")
        print(f"Match:    {match.ballchasing_id}")
        print(f"POV:      {pov}")
        print(f"Video:    {result.video} ({result.video.stat().st_size:,} bytes)")
        print(f"Length:   {result.rendered.seconds:.0f} s rendered, {result.edited.seconds:.0f} s edited")
        print(f"Took:     {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
