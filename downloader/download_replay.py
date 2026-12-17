"""Download the replay file and the players' stats of the next match of a video, and mark the match as downloaded."""

import sys
from http import HTTPStatus
from pathlib import Path

import requests

from autohighlights_common.ballchasing import TIMEOUT_SECONDS, create_session, ping
from autohighlights_common.jobs import exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import MatchFolder, MatchStatus
from autohighlights_common.repository import MatchRepository

from stats import fetch_stats

DOWNLOAD_CHUNK_BYTES = 64 * 1024
# The replay is gone from ballchasing. Any other HTTP error (such as an invalid token or rate
# limiting) leaves the match ready, so the next run tries again.
PERMANENT_HTTP_STATUSES = {HTTPStatus.NOT_FOUND, HTTPStatus.GONE}


def download_file(session: requests.Session, url: str, dest: Path) -> None:
    """Stream `url` into `dest`. `dest` only appears once the whole file has been received."""
    partial = dest.with_name(f"{dest.name}.part")
    try:
        with session.get(url, stream=True, timeout=TIMEOUT_SECONDS) as response:
            if not response.ok:
                # Read while the stream is open, so the error message can show the body.
                _ = response.content
                response.raise_for_status()
            with partial.open("wb") as file:
                for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                    file.write(chunk)
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)


def main() -> None:
    check = parse_job_arguments(__doc__).check
    session = create_session(require_env("BALLCHASING_API_TOKEN"))
    replays_dir = Path(require_env("REPLAYS_DIR"))

    with exit_on_error():
        replays_dir.mkdir(parents=True, exist_ok=True)
        if check:
            MatchRepository.check_connection()
            ping(session)
            print("Ready:    the DB and ballchasing accept the settings.")
            return
        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.READY) as match:
            if match is None:
                print("No ready matches to download.")
                return

            replay_path = replays_dir / f"{match.ballchasing_id}.replay"
            try:
                # First: a replay without stats leaves no file behind.
                stats = fetch_stats(session, str(match.ballchasing_id))
                download_file(session, match.download_url, replay_path)
            except requests.HTTPError as error:
                if error.response.status_code not in PERMANENT_HTTP_STATUSES:
                    raise
                failure = f"Download failed: HTTP {error.response.status_code} {error.response.reason}"
                matches.mark_match_failed(match, failure)
            else:
                failure = None
                matches.add_match_files(match.id, MatchFolder.REPLAYS, [replay_path.name])
                matches.mark_downloaded(match.id, stats)

        if failure:
            sys.exit(f"Match {match.ballchasing_id} marked as failed. {failure}")
        print(f"Match:    {match.ballchasing_id}")
        print(f"Replay:   {replay_path.name} ({replay_path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
