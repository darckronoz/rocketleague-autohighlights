"""Register the most recent untracked ranked doubles pro replay from ballchasing.com as a ready match."""

from autohighlights_common.ballchasing import create_session
from autohighlights_common.jobs import exit_on_error, require_env
from autohighlights_common.matches import MatchRepository, ProPlayer

from ballchasing import (
    DAYS_BACK,
    PLAYLIST,
    download_url,
    iter_recent_pro_replays,
    pro_players,
)

REPLAY_PAGE_URL = "https://ballchasing.com/replay"


def describe(pro: ProPlayer) -> str:
    return f"{pro.name} ({pro.platform}, {pro.team}{', MVP' if pro.mvp else ''})"


def main() -> None:
    session = create_session(require_env("BALLCHASING_API_TOKEN"))
    repository = MatchRepository.from_env()

    with exit_on_error(), repository as matches:
        for replay in iter_recent_pro_replays(session):
            replay_id = replay["id"]
            pros = pro_players(replay)
            if not all(pro.platform and pro.platform_id for pro in pros):
                # The renderer finds the pro in the replay by platform ID.
                print(f"Skipped:  {replay_id} has a pro player without a platform ID.")
                continue
            url = download_url(replay_id)
            if matches.insert_if_new(replay_id, url, pros):
                print(f"Title:    {replay.get('replay_title')}")
                print(f"Date:     {replay.get('date')}")
                print(f"Pros:     {', '.join(describe(pro) for pro in pros)}")
                print(f"Page:     {REPLAY_PAGE_URL}/{replay_id}")
                print(f"Download: {url}")
                return

    print(f"No new {PLAYLIST} pro replays in the last {DAYS_BACK} days.")


if __name__ == "__main__":
    main()
