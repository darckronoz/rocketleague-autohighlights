"""Record the game with OBS over its built-in WebSocket server (protocol v5).

The renderer works in its own OBS profile and scene collection, so the user's own OBS setup is left alone.
Runs with Windows Python: the OBS WebSocket server only listens on the Windows localhost.
"""

import base64
import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from pathlib import Path

import obsws_python
import websocket
from obsws_python.error import OBSSDKError
from obsws_python.subs import Subs

from errors import SetupError

OBS_WEBSOCKET_CONFIG = Path(
    os.path.expandvars(r"%APPDATA%\obs-studio\plugin_config\obs-websocket\config.json")
)
DEFAULT_WEBSOCKET_PORT = 4455
PROFILE = "autohighlights"
SCENE_COLLECTION = "autohighlights"
SCENE = "game"
CAPTURE_SOURCE = "Game Capture"
CAPTURE_KIND = "game_capture"
GAME_EXECUTABLE = "RocketLeague.exe"
# The WebSocket API cannot apply output settings while OBS runs, so they are set once by hand in the
# profile (see README.md) and only checked here: (category, name) -> (accepted values, setting to fix).
OUTPUT_SETTINGS = {
    ("Output", "Mode"): ({"Simple"}, "Output Mode: Simple"),
    ("SimpleOutput", "RecEncoder"): ({"nvenc"}, "Recording > Encoder: Hardware (NVENC, H.264)"),
    ("SimpleOutput", "RecQuality"): ({"Small"}, "Recording > Recording Quality: High Quality, Medium File Size"),
    ("SimpleOutput", "RecFormat2"): ({"mp4", "hybrid_mp4"}, "Recording > Recording Format: MPEG-4 or Hybrid MP4"),
}
WINDOW_PRIORITY_MATCH_EXECUTABLE = 2
OBS_ALIGN_TOP_LEFT = 5
OBS_ALIGN_CENTER = 0
CONNECT_TIMEOUT_SECONDS = 5
CAPTURE_TIMEOUT_SECONDS = 45
CAPTURE_MIN_BRIGHTNESS = 8
# Peak level (linear, 0-1) above which the game capture counts as making sound: about -60 dB.
AUDIO_MIN_PEAK = 0.001
OUTPUT_STATE_TIMEOUT_SECONDS = 10
FINALIZE_TIMEOUT_SECONDS = 60
FILE_STABLE_SECONDS = 2
POLL_INTERVAL_SECONDS = 0.5

# obsws-python logs its connection parameters (password included) and tracebacks
# for errors this module already reports.
logging.getLogger("obsws_python").setLevel(logging.CRITICAL)


@dataclass(frozen=True)
class FrameStats:
    rendered: int
    render_skipped: int
    encoded: int
    encode_skipped: int

    def __sub__(self, other: "FrameStats") -> "FrameStats":
        return FrameStats(*(a - b for a, b in zip(astuple(self), astuple(other))))


class AudioMeter:
    """Listens to the game capture's audio level while it is open."""

    def __init__(self, events: obsws_python.EventClient):
        self.heard = False
        self._events = events
        self._events.callback.register(self.on_input_volume_meters)

    def on_input_volume_meters(self, data) -> None:
        for source in data.inputs:
            if source["inputName"] == CAPTURE_SOURCE and any(
                peak > AUDIO_MIN_PEAK for _, peak, _ in source["inputLevelsMul"]
            ):
                self.heard = True


def websocket_settings() -> tuple[int, str]:
    try:
        config = json.loads(OBS_WEBSOCKET_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SetupError(f"Cannot read the OBS WebSocket config at {OBS_WEBSOCKET_CONFIG}: {error}") from error
    if not config.get("server_enabled"):
        raise SetupError("The OBS WebSocket server is off. Enable it in OBS: Tools > WebSocket Server Settings.")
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
    """Records at `width` x `height` pixels and `fps` frames per second."""

    def __init__(self, width: int, height: int, fps: int):
        self._width, self._height, self._fps = width, height, fps
        port, password = websocket_settings()
        self._connection = {"host": "localhost", "port": port, "password": password, "timeout": CONNECT_TIMEOUT_SECONDS}
        try:
            self._client = obsws_python.ReqClient(**self._connection)
        except (OSError, websocket.WebSocketException, OBSSDKError) as error:
            raise SetupError(f"Cannot connect to OBS on port {port}. Is OBS open? ({error})") from error

    def __enter__(self) -> "ObsRecorder":
        return self

    def __exit__(self, *_) -> None:
        self._client.disconnect()

    def prepare(self, record_dir: Path) -> None:
        """Switch OBS to the renderer's profile and scene, pointed at the game. Safe to repeat."""
        if self._client.get_record_status().output_active:
            raise SetupError("OBS is already recording. Stop that recording first.")
        self._use_profile()
        self._check_output_settings()
        self._use_scene_collection()
        self._client.set_video_settings(self._fps, 1, self._width, self._height, self._width, self._height)
        self._client.set_record_directory(str(record_dir))
        self._capture_game()
        self._mute_global_audio()

    def _use_profile(self) -> None:
        profiles = self._client.get_profile_list()
        if PROFILE not in profiles.profiles:
            raise SetupError(f"OBS has no '{PROFILE}' profile. Create it as renderer/README.md describes.")
        # OBS refuses to switch to the profile that is already current.
        if profiles.current_profile_name != PROFILE:
            self._client.set_current_profile(PROFILE)

    def _check_output_settings(self) -> None:
        wrong = []
        for (category, name), (accepted, setting) in OUTPUT_SETTINGS.items():
            parameter = self._client.get_profile_parameter(category, name)
            if (parameter.parameter_value or parameter.default_parameter_value) not in accepted:
                wrong.append(setting)
        if wrong:
            raise SetupError(
                f"Set these in OBS Settings > Output for the '{PROFILE}' profile, then press OK: {'; '.join(wrong)}."
            )

    def _use_scene_collection(self) -> None:
        collections = self._client.get_scene_collection_list()
        if collections.current_scene_collection_name == SCENE_COLLECTION:
            return
        if SCENE_COLLECTION in collections.scene_collections:
            self._client.set_current_scene_collection(SCENE_COLLECTION)
        else:
            self._client.create_scene_collection(SCENE_COLLECTION)

    def _capture_game(self) -> None:
        if SCENE not in (scene["sceneName"] for scene in self._client.get_scene_list().scenes):
            self._client.create_scene(SCENE)
        self._client.set_current_program_scene(SCENE)
        if CAPTURE_SOURCE not in (source["inputName"] for source in self._client.get_input_list().inputs):
            self._client.create_input(SCENE, CAPTURE_SOURCE, CAPTURE_KIND, {}, True)

        windows = self._client.get_input_properties_list_property_items(CAPTURE_SOURCE, "window").property_items
        window = next(
            (w["itemValue"] for w in windows if w["itemValue"].endswith(f":{GAME_EXECUTABLE}")), None
        )
        if window is None:
            raise SetupError(f"{GAME_EXECUTABLE} window not found. Open Rocket League first.")
        self._client.set_input_settings(CAPTURE_SOURCE, {
            "capture_mode": "window",
            "window": window,
            "priority": WINDOW_PRIORITY_MATCH_EXECUTABLE,
            "capture_audio": True,
            "capture_cursor": False,
        }, True)
        self._client.set_input_mute(CAPTURE_SOURCE, False)

        # Scale the game to the video size, whatever resolution it runs at.
        item_id = self._client.get_scene_item_id(SCENE, CAPTURE_SOURCE).scene_item_id
        self._client.set_scene_item_transform(SCENE, item_id, {
            "positionX": 0,
            "positionY": 0,
            "alignment": OBS_ALIGN_TOP_LEFT,
            "boundsType": "OBS_BOUNDS_SCALE_INNER",
            "boundsAlignment": OBS_ALIGN_CENTER,
            "boundsWidth": self._width,
            "boundsHeight": self._height,
        })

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
        raise SetupError(f"{CAPTURE_SOURCE} stayed black. Is Rocket League open and not minimized?")

    @contextmanager
    def audio_meter(self) -> Iterator[AudioMeter]:
        try:
            events = obsws_python.EventClient(**self._connection, subs=Subs.INPUTVOLUMEMETERS)
        except (OSError, websocket.WebSocketException, OBSSDKError) as error:
            raise SetupError(f"Cannot listen to OBS audio levels: {error}") from error
        try:
            yield AudioMeter(events)
        finally:
            events.disconnect()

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
        return self.finish(self.request_stop())

    def request_stop(self) -> Path:
        """Ask OBS to stop recording, without waiting for it, and return the file for finish()."""
        return Path(self._client.stop_record().output_path)

    def finish(self, path: Path) -> Path:
        """Return the file of the recording that was asked to stop, once OBS has finished writing it."""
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
        raise SetupError(f"OBS did not finish writing {path}")

    def abort(self) -> None:
        """Stop a recording after a failure and wait until OBS has let go of the file."""
        if self._client.get_record_status().output_active:
            self._client.stop_record()
            self._wait_for_output(active=False)

    def _wait_for_output(self, active: bool) -> None:
        deadline = time.monotonic() + OUTPUT_STATE_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._client.get_record_status().output_active == active:
                return
            time.sleep(POLL_INTERVAL_SECONDS)
        raise SetupError(f"Timed out waiting for the recording to {'start' if active else 'stop'}.")
