"""Download the most recent ranked doubles pro replay from ballchasing.com."""

import json
import os
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

API_BASE_URL = "https://ballchasing.com/api"
REPLAY_PAGE_URL = "https://ballchasing.com/replay"
PLAYLIST = "ranked-doubles"
DAYS_BACK = 7
TIMEOUT_SECONDS = 30
DOWNLOAD_CHUNK_BYTES = 64 * 1024
TEAMS = ("blue", "orange")
POC_DIR = Path(__file__).resolve().parent
ENV_FILE = POC_DIR.parent / ".env"
OUTPUT_DIR = POC_DIR / "output"


def load_api_token() -> str:
    load_dotenv(ENV_FILE)
    token = os.getenv("BALLCHASING_API_TOKEN", "").strip()
    if not token:
        sys.exit(
            "BALLCHASING_API_TOKEN is not set. Copy .env.example to .env at the repo root "
            "and add your token from https://ballchasing.com/upload"
        )
    return token


def create_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers["Authorization"] = token
    return session


def find_latest_replay(session: requests.Session) -> dict | None:
    replay_date_after = datetime.now(timezone.utc) - timedelta(days=DAYS_BACK)
    params = {
        "playlist": PLAYLIST,
        "pro": "true",
        "replay-date-after": replay_date_after.isoformat(timespec="seconds"),
        "sort-by": "replay-date",
        "sort-dir": "desc",
        "count": 1,
    }
    response = session.get(f"{API_BASE_URL}/replays", params=params, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    replays = response.json().get("list", [])
    return replays[0] if replays else None


def get_replay_details(session: requests.Session, replay_id: str) -> dict:
    response = session.get(f"{API_BASE_URL}/replays/{replay_id}", timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def iter_players(replay: dict) -> Iterator[dict]:
    for team in TEAMS:
        yield from replay.get(team, {}).get("players", [])


def player_key(player: dict) -> tuple[str, str]:
    player_id = player.get("id", {})
    return player_id.get("platform", ""), player_id.get("id", "")


def mark_pro_players(details: dict, replay_summary: dict) -> None:
    """Copy the `pro` flag, only present in the replay list response, onto the detailed players."""
    pro_keys = {player_key(player) for player in iter_players(replay_summary) if player.get("pro")}
    for player in iter_players(details):
        player["pro"] = player_key(player) in pro_keys


def download_replay_file(session: requests.Session, replay_id: str, dest: Path) -> None:
    with session.get(
        f"{API_BASE_URL}/replays/{replay_id}/file", stream=True, timeout=TIMEOUT_SECONDS
    ) as response:
        response.raise_for_status()
        with dest.open("wb") as file:
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                file.write(chunk)


def save_metadata(details: dict, dest: Path) -> None:
    dest.write_text(json.dumps(details, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    session = create_session(load_api_token())

    try:
        replay = find_latest_replay(session)
        if replay is None:
            sys.exit(f"No {PLAYLIST} pro replays found in the last {DAYS_BACK} days.")

        replay_id = replay["id"]
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        replay_path = OUTPUT_DIR / f"{replay_id}.replay"
        metadata_path = OUTPUT_DIR / f"{replay_id}.json"

        details = get_replay_details(session, replay_id)
        mark_pro_players(details, replay)
        save_metadata(details, metadata_path)
        download_replay_file(session, replay_id, replay_path)
    except requests.HTTPError as error:
        sys.exit(f"ballchasing API error: {error.response.status_code} {error.response.text}")
    except requests.RequestException as error:
        sys.exit(f"Request to ballchasing failed: {error}")

    print(f"Title:    {replay.get('replay_title')}")
    print(f"Date:     {replay.get('date')}")
    print(f"Page:     {REPLAY_PAGE_URL}/{replay_id}")
    print(f"Replay:   {replay_path}")
    print(f"Metadata: {metadata_path}")


if __name__ == "__main__":
    main()
