"""Load a .replay file into Rocket League through BakkesMod rcon and the ReplayLoader plugin.

Runs with Windows Python: BakkesMod rcon only listens on the Windows localhost.
"""

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import websocket

BAKKESMOD_DIR = Path(os.path.expandvars(r"%APPDATA%\bakkesmod\bakkesmod"))
BAKKESMOD_CONFIG = BAKKESMOD_DIR / "cfg" / "config.cfg"
STATUS_FILE = BAKKESMOD_DIR / "data" / "replayloader_status.json"
DEFAULT_RCON_PORT = 9002
PLUGIN_NAME = "replayloader"
LOAD_COMMAND = "ah_load_replay"
CONNECT_TIMEOUT_SECONDS = 5
PLUGIN_READY_TIMEOUT_SECONDS = 15
REPLAY_LOAD_TIMEOUT_SECONDS = 60
STATUS_MAX_AGE_SECONDS = 3
POLL_INTERVAL_SECONDS = 0.5


class LoaderError(Exception):
    pass


def rcon_settings() -> tuple[int, str]:
    if not BAKKESMOD_CONFIG.exists():
        raise LoaderError(f"BakkesMod config not found at {BAKKESMOD_CONFIG}")
    text = BAKKESMOD_CONFIG.read_text(encoding="utf-8", errors="replace")
    port = re.search(r'^rcon_port "(\d+)"', text, re.MULTILINE)
    password = re.search(r'^rcon_password "([^"]*)"', text, re.MULTILINE)
    if not password:
        raise LoaderError(f"rcon_password not found in {BAKKESMOD_CONFIG}")
    return int(port[1]) if port else DEFAULT_RCON_PORT, password[1]


class Rcon:
    def __init__(self, port: int, password: str):
        self._port = port
        self._password = password
        self._ws: websocket.WebSocket | None = None

    def __enter__(self) -> "Rcon":
        try:
            self._ws = websocket.create_connection(
                f"ws://127.0.0.1:{self._port}", timeout=CONNECT_TIMEOUT_SECONDS
            )
            self._ws.send(f"rcon_password {self._password}")
            authenticated = self._ws.recv() == "authyes"
        except (OSError, websocket.WebSocketException) as error:
            self.close()
            raise LoaderError(
                f"Cannot reach BakkesMod rcon on port {self._port}. "
                f"Start Rocket League with BakkesMod injected. ({error})"
            ) from error
        if not authenticated:
            self.close()
            raise LoaderError("BakkesMod rcon rejected the password")
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def send(self, command: str) -> None:
        self._ws.send(command)

    def close(self) -> None:
        if self._ws:
            self._ws.close()
            self._ws = None


def read_status() -> dict | None:
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def wait_for_status(condition: Callable[[dict], bool], timeout: float, description: str) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = read_status()
        if status and condition(status):
            return status
        time.sleep(POLL_INTERVAL_SECONDS)
    raise LoaderError(f"Timed out waiting for {description}. Last status: {read_status()}")


def is_fresh(status: dict) -> bool:
    return time.time() - status["time"] < STATUS_MAX_AGE_SECONDS


def load_replay(replay_path: Path) -> dict:
    with Rcon(*rcon_settings()) as rcon:
        rcon.send("rcon_refresh_allowed")
        rcon.send(f"plugin load {PLUGIN_NAME}")
        before = wait_for_status(
            is_fresh,
            PLUGIN_READY_TIMEOUT_SECONDS,
            "the ReplayLoader plugin (run PoC\\renderer\\plugin\\build.bat to install it)",
        )
        if before["in_replay"]:
            raise LoaderError("A replay is already open. Go back to the main menu and try again.")

        rcon.send(f'{LOAD_COMMAND} "{replay_path}"')
        status = wait_for_status(
            lambda s: s["load_count"] > before["load_count"]
            and (s["last_event"].startswith("error") or (s["in_replay"] and s["frame"] > 0)),
            REPLAY_LOAD_TIMEOUT_SECONDS,
            "the replay to start playing",
        )
    if status["last_event"].startswith("error"):
        raise LoaderError(f"The plugin could not load the replay: {status['last_event']}")
    return status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("replay", type=Path, help="path to the .replay file")
    replay_path = parser.parse_args().replay.resolve()
    if not replay_path.is_file():
        sys.exit(f"Replay file not found: {replay_path}")

    try:
        status = load_replay(replay_path)
    except LoaderError as error:
        sys.exit(str(error))

    print(f"Playing:  {replay_path}")
    print(f"Frame:    {status['frame']} / {status['num_frames']}")


if __name__ == "__main__":
    main()
