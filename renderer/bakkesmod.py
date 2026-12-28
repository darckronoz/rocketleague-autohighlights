"""Play a replay in Rocket League through BakkesMod rcon and the AutoHighlights plugin (plugin/AutoHighlights.cpp).

Runs with Windows Python: BakkesMod rcon only listens on the Windows localhost.
"""

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import websocket

from autohighlights_common.highlights import ReplayPlayer

from errors import ReplayFailed, ReplayRejected, SetupError
from events import ReplayGoals

BAKKESMOD_DIR = Path(os.path.expandvars(r"%APPDATA%\bakkesmod\bakkesmod"))
BAKKESMOD_CONFIG = BAKKESMOD_DIR / "cfg" / "config.cfg"
STATUS_FILE = BAKKESMOD_DIR / "data" / "autohighlights_status.json"
BOOST_LOG_FILE = BAKKESMOD_DIR / "data" / "autohighlights_boost.csv"
POV_LOG_FILE = BAKKESMOD_DIR / "data" / "autohighlights_pov.csv"
FRAMES_LOG_FILE = BAKKESMOD_DIR / "data" / "autohighlights_frames.csv"
CARS_LOG_FILE = BAKKESMOD_DIR / "data" / "autohighlights_cars.csv"
PLUGIN_NAME = "autohighlights"
PLUGIN_VERSION = "1.6.0"
LOAD_COMMAND = "autohighlights_load"
VIEW_COMMAND = "autohighlights_view"
DIRECTOR_COMMAND = "autohighlights_director"
SPEED_COMMAND = "autohighlights_speed"
SEEK_COMMAND = "autohighlights_seek"
SEEK_TIME_COMMAND = "autohighlights_seek_time"
RELEASE_COMMAND = "autohighlights_release"
EXIT_COMMAND = "autohighlights_exit"
DEFAULT_RCON_PORT = 9002
CONNECT_TIMEOUT_SECONDS = 5
POLL_INTERVAL_SECONDS = 0.5
STATUS_MAX_AGE_SECONDS = 3
PLUGIN_READY_TIMEOUT_SECONDS = 15
EXIT_TIMEOUT_SECONDS = 30
LOAD_TIMEOUT_SECONDS = 60
VIEW_TIMEOUT_SECONDS = 10
SPEED_TIMEOUT_SECONDS = 10
SEEK_TIMEOUT_SECONDS = 30
# A jump takes about 0.5 s. One to a time that the replay's clock skips never ends, so it is given up sooner. The clock
# skips about 8 s after each goal: these many steps back get past that.
SEEK_TIME_TIMEOUT_SECONDS = 5
SEEK_BACK_SECONDS = 4.0
SEEK_BACK_STEPS = 3
RELEASE_TIMEOUT_SECONDS = 10
SEEK_TOLERANCE_FRAMES = 5
SEEK_TOLERANCE_SECONDS = 0.25
SPEED_TOLERANCE = 0.001
END_MARGIN_FRAMES = 2
NEAR_END_RATIO = 0.95
END_STALL_SECONDS = 3
STUCK_SECONDS = 10
STATUS_LOST_SECONDS = 10
VIEW_LOST_SECONDS = 3
CONSOLE_HINT = "Look for its errors in the BakkesMod console (F6)."
BUILD_HINT = r"Run renderer\plugin\build.bat, then 'plugin reload autohighlights' in the BakkesMod console (F6)."


def rcon_settings() -> tuple[int, str]:
    if not BAKKESMOD_CONFIG.exists():
        raise SetupError(f"BakkesMod config not found at {BAKKESMOD_CONFIG}. Is BakkesMod installed?")
    text = BAKKESMOD_CONFIG.read_text(encoding="utf-8", errors="replace")
    port = re.search(r'^rcon_port "(\d+)"', text, re.MULTILINE)
    password = re.search(r'^rcon_password "([^"]*)"', text, re.MULTILINE)
    if not password:
        raise SetupError(f"rcon_password not found in {BAKKESMOD_CONFIG}")
    return int(port[1]) if port else DEFAULT_RCON_PORT, password[1]


def read_status() -> dict | None:
    """The plugin's last status, or None if there is none that is up to date."""
    try:
        status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return status if time.time() - status["time"] < STATUS_MAX_AGE_SECONDS else None


def wait_for_status(condition: Callable[[dict], bool], timeout: float) -> dict | None:
    """The first up-to-date status that meets `condition`, or None if none does within `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = read_status()
        if status and condition(status):
            return status
        time.sleep(POLL_INTERVAL_SECONDS)
    return None


def is_error(status: dict) -> bool:
    return status["last_event"].startswith("error")


def read_log(path: Path, what: str) -> str:
    """A log the plugin wrote from release() on. It is complete once exit_replay() has returned."""
    try:
        log = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SetupError(f"The AutoHighlights plugin wrote no {what} log at {path}. {CONSOLE_HINT}") from None
    if len(log.splitlines()) < 2:
        raise SetupError(f"The AutoHighlights plugin's {what} log at {path} has no samples. {CONSOLE_HINT}")
    return log


@dataclass(frozen=True)
class LoadedReplay:
    """The replay the plugin loaded: its players, its goals, or None if the plugin could not read them, how many frames
    it has, how many it says it recorded a second, which it may not have kept to, and its clock on its first frame."""

    players: tuple[ReplayPlayer, ...]
    goals: ReplayGoals | None
    num_frames: int
    record_fps: float
    start_seconds: float


class JumpNotDone(ReplayFailed):
    """The replay didn't get to where it was to jump in time."""


class RocketLeague:
    def __init__(self):
        self._port, self._password = rcon_settings()

    def send(self, *commands: str) -> None:
        """Send commands over a new rcon connection: BakkesMod drops idle connections after a few seconds."""
        try:
            connection = websocket.create_connection(f"ws://127.0.0.1:{self._port}", timeout=CONNECT_TIMEOUT_SECONDS)
        except (OSError, websocket.WebSocketException) as error:
            raise SetupError(
                f"Cannot reach BakkesMod rcon on port {self._port}. "
                f"Start Rocket League with BakkesMod injected. ({error})"
            ) from error
        try:
            connection.send(f"rcon_password {self._password}")
            if connection.recv() != "authyes":
                raise SetupError("BakkesMod rcon rejected the password.")
            for command in commands:
                connection.send(command)
        except (OSError, websocket.WebSocketException) as error:
            raise SetupError(f"Lost the BakkesMod rcon connection: {error}") from error
        finally:
            connection.close()

    def check_rcon(self) -> None:
        """Connect to BakkesMod rcon and sign in, as every command does. Raises SetupError if it can't."""
        self.send()

    def status(self) -> dict:
        status = read_status()
        if status is None:
            raise SetupError("The AutoHighlights plugin status is not updating. Is Rocket League still running?")
        return status

    def ensure_plugin(self) -> None:
        """Load the plugin unless it already runs, so BakkesMod's "plugin loaded" notice stays out of the video."""
        status = read_status()
        if status is None:
            self.send("rcon_refresh_allowed", f"plugin load {PLUGIN_NAME}")
            status = wait_for_status(lambda _: True, PLUGIN_READY_TIMEOUT_SECONDS)
            if status is None:
                raise SetupError(f"The AutoHighlights plugin did not start. {BUILD_HINT}")
        if status.get("version") != PLUGIN_VERSION:
            raise SetupError(
                f"Rocket League runs version {status.get('version')} of the AutoHighlights plugin, "
                f"the renderer needs {PLUGIN_VERSION}. {BUILD_HINT}"
            )

    def exit_replay(self) -> None:
        if not self.status()["in_replay"]:
            return
        self.send(EXIT_COMMAND)
        if wait_for_status(lambda s: not s["in_replay"], EXIT_TIMEOUT_SECONDS) is None:
            raise SetupError(f"Rocket League did not leave the replay within {EXIT_TIMEOUT_SECONDS} s.")

    def load(self, replay_path: Path) -> LoadedReplay:
        """Load the replay paused on its first frame and return its players and goals."""
        if '"' in str(replay_path):
            raise SetupError(f"The replay path cannot contain quotes: {replay_path}")
        load_count = self.status()["load_count"]
        self.send(f'{LOAD_COMMAND} "{replay_path}"')
        status = wait_for_status(
            lambda s: s["load_count"] > load_count and (is_error(s) or s["last_event"] == "held"),
            LOAD_TIMEOUT_SECONDS,
        )
        if status is None:
            raise ReplayFailed(f"The replay did not start within {LOAD_TIMEOUT_SECONDS} s.")
        if is_error(status):
            raise SetupError(f"The plugin could not load {replay_path}: {status['last_event']}")
        if status["file_corrupted"]:
            raise ReplayRejected("Rocket League reports the replay file as corrupted.")
        return LoadedReplay(tuple(ReplayPlayer.from_status(player) for player in status["players"]),
                            ReplayGoals.from_status(status), status["num_frames"], status["record_fps"],
                            status["replay_seconds"])

    def view(self, player: ReplayPlayer) -> None:
        """Follow the player in player view, with the HUD the plugin sets."""
        self.send(f'{VIEW_COMMAND} "{player.key}"')
        status = wait_for_status(
            lambda s: is_error(s) or (s["view"] is not None and s["view"]["player"] == player.key and s["view"]["ok"]),
            VIEW_TIMEOUT_SECONDS,
        )
        if status is None or is_error(status):
            last = status or read_status()
            raise ReplayFailed(f"Could not follow {player.describe()} in the replay. Last status: {last}")

    def director(self) -> None:
        """Show the replay from the automatic director camera, with no HUD."""
        self.send(DIRECTOR_COMMAND)
        status = wait_for_status(
            lambda s: is_error(s) or (s["view"] is not None and not s["view"]["player"] and s["view"]["ok"]),
            VIEW_TIMEOUT_SECONDS,
        )
        if status is None or is_error(status):
            raise ReplayFailed(f"Could not use the director camera. Last status: {status or read_status()}")

    def set_speed(self, factor: float, changes: Sequence[tuple[float, float]] = ()) -> None:
        """Play the replay at this speed, from 0.1 to 1 (normal), until it is left. Each of `changes`, in order, is a
        time of the replay's clock and the speed to change to there. A jump or another speed cancels those pending."""
        changed = "".join(f' "{seconds:.3f}" "{speed}"' for seconds, speed in changes)
        self.send(f'{SPEED_COMMAND} "{factor}"{changed}')
        status = wait_for_status(
            lambda s: is_error(s) or (abs(s.get("speed", 0) - factor) < SPEED_TOLERANCE
                                      and s.get("speed_changes") == len(changes)),
            SPEED_TIMEOUT_SECONDS,
        )
        if status is None or is_error(status):
            what = f"{factor}{f', with {len(changes)} changes' if changes else ''}"
            raise ReplayFailed(f"Could not set the replay's speed to {what}. Last status: {status or read_status()}")

    def seek(self, frame: int) -> float:
        """Pause the replay on a frame, before or after the one it shows, until release(), and return the replay's
        clock there. This closes the logs."""
        return self._seek(f'{SEEK_COMMAND} "{frame}"', f"frame {frame}",
                          lambda s: abs(s["frame"] - frame) <= SEEK_TOLERANCE_FRAMES)

    def seek_time(self, seconds: float) -> float:
        """seek() to a time of the replay's clock, or to some seconds before it if the clock skips that time."""
        first_failure = None
        for step in range(SEEK_BACK_STEPS + 1):
            time_there = seconds - step * SEEK_BACK_SECONDS
            try:
                return self._seek(f'{SEEK_TIME_COMMAND} "{time_there:.3f}"', f"{time_there:.1f} s",
                                  lambda s: abs(s["replay_seconds"] - time_there) <= SEEK_TOLERANCE_SECONDS,
                                  SEEK_TIME_TIMEOUT_SECONDS)
            except JumpNotDone as error:
                first_failure = first_failure or error
        raise first_failure

    def _seek(self, command: str, target: str, arrived: Callable[[dict], bool],
              timeout: float = SEEK_TIMEOUT_SECONDS) -> float:
        self.send(command)
        status = wait_for_status(lambda s: is_error(s) or (s["last_event"] == "sought" and arrived(s)), timeout)
        if status is None:
            raise JumpNotDone(f"The replay did not jump to {target}. Last status: {read_status()}")
        if is_error(status):
            raise ReplayFailed(f"The replay did not jump to {target}. Last status: {status}")
        return status["replay_seconds"]

    def release(self, token: str, end_seconds: float | None = None) -> None:
        """Resume the replay that load() or seek() left paused. The plugin writes `token`, letters and digits only, into the
        frames log, so the log of this attempt can't be mistaken for an older one. With `end_seconds`, the replay
        pauses on that time of its clock, or just before its last frame. See wait_for_pause()."""
        end = "" if end_seconds is None else f' "{end_seconds:.3f}"'
        self.send(f'{RELEASE_COMMAND} "{token}"{end}')
        status = wait_for_status(
            lambda s: is_error(s) or (s["last_event"] == "released" and not s["paused"]), RELEASE_TIMEOUT_SECONDS
        )
        if status is None or is_error(status):
            raise ReplayFailed(f"The replay did not resume. Last status: {status or read_status()}")

    def boost_log(self) -> str:
        return read_log(BOOST_LOG_FILE, "boost")

    def pov_log(self) -> str:
        return read_log(POV_LOG_FILE, "POV")

    def cars_log(self) -> str:
        return read_log(CARS_LOG_FILE, "cars")

    def frames_log(self) -> str | None:
        """The frames log, or None if there is none. Unlike the other logs, the render doesn't need it: without it,
        the match only gives no shorts."""
        try:
            return FRAMES_LOG_FILE.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def wait_for_end(self, check: Callable[[], None], max_seconds: int) -> tuple[float, ...]:
        """Block until the replay finishes playing. See _wait()."""
        return self._wait(lambda s: s["num_frames"] > 0 and s["frame"] >= s["num_frames"] - END_MARGIN_FRAMES, check,
                          max_seconds)

    def wait_for_pause(self, check: Callable[[], None], max_seconds: float) -> tuple[float, ...]:
        """Block until the replay pauses on the end release() was given. See _wait()."""
        return self._wait(lambda s: s["last_event"] == "ended", check, max_seconds)

    def _wait(self, done: Callable[[dict], bool], check: Callable[[], None], max_seconds: float) -> tuple[float, ...]:
        """Block until a status is `done`, calling `check` on every poll. Returns
        the game's frame rate from each status written during playback. A replay still playing after `max_seconds`
        counts as stuck.

        The last frames sometimes stop advancing short of num_frames, so a stall near the end also counts
        as the end. A stall earlier means playback is stuck.
        """
        now = time.monotonic()
        deadline = now + max_seconds
        last_frame, last_change, last_seen, view_lost_since = None, now, now, None
        game_fps: dict[float, float] = {}
        while time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL_SECONDS)
            check()
            now = time.monotonic()
            status = read_status()
            if status is None:
                if now - last_seen > STATUS_LOST_SECONDS:
                    raise ReplayFailed("The plugin status stopped updating during playback. Did Rocket League crash?")
                continue
            last_seen = now
            game_fps[status["time"]] = status["game_fps"]

            frame, total = status["frame"], status["num_frames"]
            if not status["in_replay"]:
                raise ReplayFailed(f"Rocket League left the replay at frame {last_frame}.")
            if done(status):
                return tuple(game_fps.values())

            if status["view"] and status["view"]["ok"]:
                view_lost_since = None
            else:
                view_lost_since = view_lost_since or now
                if now - view_lost_since >= VIEW_LOST_SECONDS:
                    raise ReplayFailed(f"Lost the view at frame {frame} of {total}: {status['view']}")

            if frame != last_frame:
                last_frame, last_change = frame, now
                continue
            stalled = now - last_change
            if total > 0 and frame > total * NEAR_END_RATIO and stalled >= END_STALL_SECONDS:
                return tuple(game_fps.values())
            if stalled >= STUCK_SECONDS:
                raise ReplayFailed(f"Replay playback is stuck at frame {frame} of {total}.")
        raise ReplayFailed(f"The replay did not get to its end within {max_seconds:.0f} s.")
