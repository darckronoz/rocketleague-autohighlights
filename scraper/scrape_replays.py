"""Register the most recent untracked pro replays of a playlist from ballchasing.com as ready matches."""

from collections.abc import Iterable

import requests

from autohighlights_common.ballchasing import create_session, ping
from autohighlights_common.jobs import (
    ORCHESTRATOR_HINT,
    JobExit,
    exit_job,
    exit_on_error,
    parse_count,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import MatchRepository
from autohighlights_common.settings import ScraperJobSettings

from ballchasing import download_url, iter_recent_pro_replays, pro_players

REPLAY_PAGE_URL = "https://ballchasing.com/replay"


def scrape_count() -> int:
    """How many new replays a run registers, from SCRAPE_COUNT."""
    try:
        return parse_count("SCRAPE_COUNT", require_env("SCRAPE_COUNT", ORCHESTRATOR_HINT))
    except ValueError as error:
        exit_job(JobExit.SETUP, str(error))


def register_new_replays(replays: Iterable[dict], matches: MatchRepository, count: int) -> int:
    """Register the first `count` replays that are not tracked yet as ready matches, and print each one. Reads no
    further than it needs to. Returns how many it registered."""
    registered = 0
    for replay in replays:
        replay_id = replay["id"]
        pros = pro_players(replay)
        if not all(pro.platform and pro.platform_id for pro in pros):
            # The renderer finds the pro in the replay by platform ID.
            print(f"Skipped:  {replay_id} has a pro player without a platform ID.")
            continue
        url = download_url(replay_id)
        if not matches.insert_if_new(replay_id, url, pros):
            continue
        registered += 1
        print(f"Title:    {replay.get('replay_title')}")
        print(f"Date:     {replay.get('date')}")
        print(f"Pros:     {', '.join(pro.describe() for pro in pros)}")
        print(f"Page:     {REPLAY_PAGE_URL}/{replay_id}")
        print(f"Download: {url}")
        print()
        if registered == count:
            break
    return registered


def check_ready(session: requests.Session) -> None:
    """Connect to the DB and make sure ballchasing accepts the token, without registering any replay. SCRAPE_COUNT is
    left out: the orchestrator sets it for each run."""
    with exit_on_error():
        MatchRepository.check_connection()
        ping(session)
    print("Ready:    the DB and ballchasing accept the settings.")


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = ScraperJobSettings.from_env().scraper
    session = create_session(require_env("BALLCHASING_API_TOKEN"))
    if check:
        check_ready(session)
        return
    count = scrape_count()
    repository = MatchRepository.from_env()

    with exit_on_error(), repository as matches:
        replays = iter_recent_pro_replays(session, settings.playlist, settings.days_back)
        registered = register_new_replays(replays, matches, count)

    window = f"{settings.playlist} pro replays in the last {settings.days_back} days"
    if registered == count:
        print(f"Registered: {registered} new {'replay' if registered == 1 else 'replays'}.")
    elif registered:
        print(f"Registered {registered} of {count}: no more new {window}.")
    else:
        print(f"No new {window}.")


if __name__ == "__main__":
    main()
