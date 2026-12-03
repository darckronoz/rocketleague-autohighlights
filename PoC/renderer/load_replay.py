"""Load a .replay file into Rocket League through BakkesMod rcon and the ReplayLoader plugin.

Runs with Windows Python: BakkesMod rcon only listens on the Windows localhost.
"""

import argparse
import sys
from pathlib import Path

from bakkesmod import BakkesModError, Rcon, is_fresh, wait_for_status

PLUGIN_NAME = "replayloader"
LOAD_COMMAND = "ah_load_replay"
RELEASE_COMMAND = "ah_release"
PLUGIN_READY_TIMEOUT_SECONDS = 15
REPLAY_LOAD_TIMEOUT_SECONDS = 60
RELEASE_TIMEOUT_SECONDS = 10


def is_error(status: dict) -> bool:
    return status["last_event"].startswith("error")


def load_replay(rcon: Rcon, replay_path: Path, hold: bool = False) -> dict:
    """Load the replay and return the plugin status once it plays, or is paused on its
    first frame when hold is set."""
    rcon.send("rcon_refresh_allowed")
    rcon.send(f"plugin load {PLUGIN_NAME}")
    before = wait_for_status(
        is_fresh,
        PLUGIN_READY_TIMEOUT_SECONDS,
        "the ReplayLoader plugin (run PoC\\renderer\\plugin\\build.bat to install it)",
    )
    if before["in_replay"]:
        raise BakkesModError("A replay is already open. Go back to the main menu and try again.")

    rcon.send(f'{LOAD_COMMAND} "{replay_path}"' + (" hold" if hold else ""))
    status = wait_for_status(
        lambda s: s["load_count"] > before["load_count"]
        and (is_error(s) or (s["in_replay"] and (s["paused"] if hold else s["frame"] > 0))),
        REPLAY_LOAD_TIMEOUT_SECONDS,
        "the replay to start",
    )
    if is_error(status):
        raise BakkesModError(f"The plugin could not load the replay: {status['last_event']}")
    return status


def release_replay(rcon: Rcon) -> None:
    """Resume a replay that load_replay(hold=True) left paused on its first frame."""
    rcon.send(RELEASE_COMMAND)
    status = wait_for_status(
        lambda s: is_error(s) or (s["last_event"] == "released" and not s["paused"]),
        RELEASE_TIMEOUT_SECONDS,
        "the replay to resume",
    )
    if is_error(status):
        raise BakkesModError(f"The plugin could not resume the replay: {status['last_event']}")


def resolve_replay_path(raw_path: str) -> Path:
    replay_path = Path(raw_path).resolve()
    if not replay_path.is_file():
        sys.exit(f"Replay file not found: {replay_path}")
    return replay_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("replay", help="path to the .replay file")
    replay_path = resolve_replay_path(parser.parse_args().replay)

    try:
        with Rcon() as rcon:
            status = load_replay(rcon, replay_path)
    except BakkesModError as error:
        sys.exit(str(error))

    print(f"Playing:  {replay_path}")
    print(f"Frame:    {status['frame']} / {status['num_frames']}")


if __name__ == "__main__":
    main()
