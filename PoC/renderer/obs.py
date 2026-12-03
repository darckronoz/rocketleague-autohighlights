"""Control OBS recording over its built-in WebSocket server (protocol v5).

Runs with Windows Python: the OBS WebSocket server only listens on the Windows localhost.
"""

import base64
import json
import logging
import os
import time
from dataclasses import astuple, dataclass
from pathlib import Path

import obsws_python
import websocket
from obsws_python.error import OBSSDKError

OBS_WEBSOCKET_CONFIG = Path(
    os.path.expandvars(r"%APPDATA%\obs-studio\plugin_config\obs-websocket\config.json")
)
DEFAULT_WEBSOCKET_PORT = 4455
SCENE = "game"
CAPTURE_SOURCE = "Game Capture"
GAME_EXECUTABLE = "RocketLeague.exe"
VIDEO_WIDTH = 2560
VIDEO_HEIGHT = 1440
FPS = 120
WINDOW_PRIORITY_MATCH_EXECUTABLE = 2
CONNECT_TIMEOUT_SECONDS = 5
CAPTURE_TIMEOUT_SECONDS = 45
CAPTURE_MIN_BRIGHTNESS = 8
OUTPUT_STATE_TIMEOUT_SECONDS = 10
FINALIZE_TIMEOUT_SECONDS = 60
FILE_STABLE_SECONDS = 2
POLL_INTERVAL_SECONDS = 0.5

# obsws-python logs its connection parameters (password included) and tracebacks
# for errors this module already reports.
logging.getLogger("obsws_python").setLevel(logging.CRITICAL)


class ObsError(Exception):
    pass


@dataclass(frozen=True)
class FrameStats:
    rendered: int
    render_skipped: int
    encoded: int
    encode_skipped: int

    def __sub__(self, other: "FrameStats") -> "FrameStats":
        return FrameStats(*(a - b for a, b in zip(astuple(self), astuple(other))))


def websocket_settings() -> tuple[int, str]:
    try:
        config = json.loads(OBS_WEBSOCKET_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ObsError(f"Cannot read the OBS WebSocket config at {OBS_WEBSOCKET_CONFIG}: {error}") from error
    if not config.get("server_enabled"):
        raise ObsError("The OBS WebSocket server is off. Enable it in OBS: Tools > WebSocket Server Settings.")
    password = config.get("server_password", "") if config.get("auth_required") else ""
    return config.get("server_port", DEFAULT_WEBSOCKET_PORT), password


def average_brightness(bmp_data_url: str) -> float:
    """Average color value (0-255) of an uncompressed 24/32-bit BMP data URL."""
    raw = base64.b64decode(bmp_data_url.split(",", 1)[1])
    pixel_offset = int.from_bytes(raw[10:14], "little")
    bytes_per_pixel = int.from_bytes(raw[28:30], "little") // 8
    color_bytes = [b for i, b in enumerate(raw[pixel_offset:]) if i % bytes_per_pixel < 3]
    return sum(color_bytes) / max(len(color_bytes), 1)


class ObsRecorder:
    def __init__(self):
        port, password = websocket_settings()
        try:
            self._client = obsws_python.ReqClient(
                host="localhost", port=port, password=password, timeout=CONNECT_TIMEOUT_SECONDS
            )
        except (OSError, websocket.WebSocketException, OBSSDKError) as error:
            raise ObsError(f"Cannot connect to OBS on port {port}. Is OBS open? ({error})") from error

    def __enter__(self) -> "ObsRecorder":
        return self

    def __exit__(self, *_) -> None:
        self._client.disconnect()

    def prepare(self, record_dir: Path) -> None:
        """Point OBS at the game and the project's recording settings. Safe to repeat."""
        if self._client.get_record_status().output_active:
            raise ObsError("OBS is already recording. Stop that recording first.")
        self._set_video_settings()
        self._client.set_record_directory(str(record_dir))
        self._client.set_current_program_scene(SCENE)
        self._capture_game()
        self._mute_global_audio()

    def _set_video_settings(self) -> None:
        wanted = (FPS, 1, VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_WIDTH, VIDEO_HEIGHT)
        current = self._client.get_video_settings()
        if (current.fps_numerator, current.fps_denominator, current.base_width, current.base_height,
                current.output_width, current.output_height) != wanted:
            self._client.set_video_settings(*wanted)

    def _capture_game(self) -> None:
        windows = self._client.get_input_properties_list_property_items(CAPTURE_SOURCE, "window").property_items
        window = next(
            (w["itemValue"] for w in windows if w["itemValue"].endswith(f":{GAME_EXECUTABLE}")), None
        )
        if window is None:
            raise ObsError(f"{GAME_EXECUTABLE} window not found. Open Rocket League first.")
        self._client.set_input_settings(CAPTURE_SOURCE, {
            "capture_mode": "window",
            "window": window,
            "priority": WINDOW_PRIORITY_MATCH_EXECUTABLE,
            "capture_audio": True,
        }, True)

    def _mute_global_audio(self) -> None:
        special = self._client.get_special_inputs()
        for name in (special.desktop1, special.desktop2, special.mic1, special.mic2, special.mic3, special.mic4):
            if name:
                self._client.set_input_mute(name, True)

    def wait_for_capture(self) -> None:
        """Wait until Game Capture shows a picture: it needs a few seconds to hook the game."""
        deadline = time.monotonic() + CAPTURE_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            screenshot = self._client.get_source_screenshot(CAPTURE_SOURCE, "bmp", 64, 36, -1)
            if average_brightness(screenshot.image_data) > CAPTURE_MIN_BRIGHTNESS:
                return
            time.sleep(1)
        raise ObsError(f"{CAPTURE_SOURCE} stayed black. Is Rocket League visible and hooked by OBS?")

    def frame_stats(self) -> FrameStats:
        stats = self._client.get_stats()
        return FrameStats(stats.render_total_frames, stats.render_skipped_frames,
                          stats.output_total_frames, stats.output_skipped_frames)

    def recorded_seconds(self) -> float:
        return self._client.get_record_status().output_duration / 1000

    def start(self) -> None:
        self._client.start_record()
        self._wait_for_output(active=True)

    def stop(self) -> Path:
        """Stop recording and return the file once OBS has finished writing it."""
        path = Path(self._client.stop_record().output_path)
        self._wait_for_output(active=False)
        # OBS keeps writing (e.g. the MP4 index) for a moment after the output stops.
        deadline = time.monotonic() + FINALIZE_TIMEOUT_SECONDS
        last_size, stable_since = -1, None
        while time.monotonic() < deadline:
            size = path.stat().st_size if path.exists() else -1
            if size > 0 and size == last_size:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= FILE_STABLE_SECONDS:
                    return path
            else:
                stable_since = None
            last_size = size
            time.sleep(POLL_INTERVAL_SECONDS)
        raise ObsError(f"OBS did not finish writing {path}")

    def abort(self) -> None:
        """Stop a recording after a failure. The partial file is kept."""
        try:
            if self._client.get_record_status().output_active:
                self._client.stop_record()
        except OBSSDKError:
            pass

    def _wait_for_output(self, active: bool) -> None:
        deadline = time.monotonic() + OUTPUT_STATE_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._client.get_record_status().output_active == active:
                return
            time.sleep(POLL_INTERVAL_SECONDS)
        raise ObsError(f"Timed out waiting for the recording to {'start' if active else 'stop'}")
