"""Register the most recent untracked ranked doubles pro replay from ballchasing.com as a ready match."""

import os
import sys

import psycopg
import requests

from ballchasing import (
    DAYS_BACK,
    PLAYLIST,
    create_session,
    download_url,
    iter_recent_pro_replays,
    pro_player_names,
)
from matches import MatchRepository

REPLAY_PAGE_URL = "https://ballchasing.com/replay"


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        sys.exit(f"{name} is not set. Add it to the .env file at the repo root.")
    return value


def main() -> None:
    session = create_session(require_env("BALLCHASING_API_TOKEN"))
    repository = MatchRepository(
        host=require_env("POSTGRES_HOST"),
        dbname=require_env("POSTGRES_DB"),
        user=require_env("POSTGRES_USER"),
        password=require_env("POSTGRES_PASSWORD"),
    )

    try:
        with repository as matches:
            for replay in iter_recent_pro_replays(session):
                replay_id = replay["id"]
                url = download_url(replay_id)
                pros = pro_player_names(replay)
                if matches.insert_if_new(replay_id, url, pros):
                    print(f"Title:    {replay.get('replay_title')}")
                    print(f"Date:     {replay.get('date')}")
                    print(f"Pros:     {', '.join(pros)}")
                    print(f"Page:     {REPLAY_PAGE_URL}/{replay_id}")
                    print(f"Download: {url}")
                    return
    except requests.HTTPError as error:
        sys.exit(f"ballchasing API error: {error.response.status_code} {error.response.text}")
    except requests.RequestException as error:
        sys.exit(f"Request to ballchasing failed: {error}")
    except psycopg.Error as error:
        sys.exit(f"Database error: {error}")

    print(f"No new {PLAYLIST} pro replays in the last {DAYS_BACK} days.")


if __name__ == "__main__":
    main()
