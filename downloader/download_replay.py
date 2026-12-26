"""Download the replay file and the players' stats of the next match of a video, and mark the match as downloaded."""

import sys
from pathlib import Path

import requests

from autohighlights_common.ballchasing import create_session, download_file, gone, ping
from autohighlights_common.jobs import exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import MatchFolder, MatchStatus
from autohighlights_common.repository import MatchRepository

from stats import fetch_stats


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
                if not gone(error):
                    # Such as an invalid token or rate limiting: the match stays ready, so the next run tries again.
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
