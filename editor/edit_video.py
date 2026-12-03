"""Bring the rendered video of the oldest rendered match back to normal speed, and mark the match as edited."""

import sys
import time
from pathlib import Path

from autohighlights_common.files import require_free_space, write_atomically
from autohighlights_common.jobs import exit_on_error, require_env
from autohighlights_common.matches import MatchRepository, MatchStatus

from media import EditFailed, probe, restore_speed

VIDEO_SUFFIX = ".mp4"


def main() -> None:
    renders_dir = Path(require_env("RENDERS_DIR"))
    edits_dir = Path(require_env("EDITS_DIR"))

    with exit_on_error():
        edits_dir.mkdir(parents=True, exist_ok=True)
        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.RENDERED) as match:
            if match is None:
                print("No rendered matches to edit.")
                return

            source = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
            if not source.is_file():
                sys.exit(f"Rendered video not found: {source}. Check RENDERS_HOST_DIR, "
                         f"or set match {match.id} back to 'downloaded' to render it again.")
            require_free_space(edits_dir, source.stat().st_size)

            video = edits_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
            started = time.monotonic()
            try:
                rendered = probe(source)
                with write_atomically(video) as partial:
                    restore_speed(source, partial, match.render_speed)
                    edited = probe(partial)
            except EditFailed as error:
                failure = f"Edit failed: {error}"
                matches.mark_failed(match.id, failure)
            else:
                failure = None
                matches.update_status(match.id, MatchStatus.EDITED)

        if failure:
            sys.exit(f"Match {match.ballchasing_id} marked as failed. {failure}")
        print(f"Match:    {match.ballchasing_id}")
        print(f"Speed:    {match.render_speed}x")
        print(f"Video:    {video} ({video.stat().st_size:,} bytes)")
        print(f"Length:   {rendered.seconds:.0f} s rendered, {edited.seconds:.0f} s edited")
        print(f"Fps:      {float(rendered.fps):g} rendered, {float(edited.fps):g} edited")
        print(f"Took:     {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
