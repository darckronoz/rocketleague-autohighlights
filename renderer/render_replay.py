"""Record the replay of the oldest downloaded match from a pro player's view, and mark the match as rendered.

Runs with Windows Python: it drives Rocket League (BakkesMod rcon) and OBS, which only listen on the Windows localhost.
"""

import os
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import websocket
from dotenv import load_dotenv
from obsws_python.error import OBSSDKError

from autohighlights_common.jobs import exit_on_error, require_env
from autohighlights_common.matches import Match, MatchRepository, MatchStatus, ProPlayer

import game_window
from bakkesmod import RocketLeague
from errors import ReplayFailed, ReplayRejected, SetupError
from obs import FrameStats, ObsRecorder
from players import choose_pro

RENDERER_DIR = Path(__file__).resolve().parent
ENV_FILE = RENDERER_DIR.parent / ".env"
# Used when .env leaves them out. The replays one is also the downloader's compose.yml default.
DEFAULT_REPLAYS_DIR = "../data/replays"
DEFAULT_RENDERS_DIR = "../data/renders"
PARTIAL_DIR_NAME = ".partial"
VIDEO_SUFFIX = ".mp4"
MAX_RENDER_ATTEMPTS = 3
MIN_FREE_DISK_BYTES = 20 * 1024**3
AUDIO_CHECK_SECONDS = 15
SPEEDS = (1, 2, 4)
VIDEO_FPS_CHOICES = (60, 30)
# Below this share of the recording fps, the game drew too few frames and OBS had to repeat some.
GAME_FPS_TOLERANCE = 0.95


@dataclass(frozen=True)
class Playback:
    """How fast the replay plays, and the frame rate of the video once the editor slows it back to normal speed."""

    speed: int
    video_fps: int

    @property
    def record_fps(self) -> int:
        return self.speed * self.video_fps


@dataclass(frozen=True)
class Render:
    pro: ProPlayer
    video: Path
    seconds: float
    frames: FrameStats
    game_fps: tuple[float, ...]


def choice_setting(name: str, choices: tuple[int, ...]) -> int:
    """An integer setting from the environment that must be one of `choices`. The first one is the default."""
    value = (os.getenv(name) or str(choices[0])).strip()
    if value not in {str(choice) for choice in choices}:
        sys.exit(f"{name} must be one of {', '.join(map(str, choices))}, not '{value}'.")
    return int(value)


def resolve_dir(env_name: str, default: str) -> Path:
    """A folder from the environment. Relative paths are relative to the renderer folder, like the other jobs'."""
    return (RENDERER_DIR / (os.getenv(env_name) or default)).resolve()


def check_free_space(folder: Path) -> None:
    free = shutil.disk_usage(folder).free
    if free < MIN_FREE_DISK_BYTES:
        raise SetupError(f"Only {free / 1024**3:.1f} GB free in {folder}. The renderer needs {MIN_FREE_DISK_BYTES // 1024**3} GB.")


def clear_folder(folder: Path) -> None:
    for path in folder.iterdir():
        if path.is_file():
            path.unlink()


@contextmanager
def exit_on_setup_error() -> Iterator[None]:
    """Turn a broken setup into a one-line message and a non-zero exit code."""
    try:
        yield
    except SetupError as error:
        sys.exit(str(error))
    except OBSSDKError as error:
        sys.exit(f"OBS request failed: {error}")
    except (websocket.WebSocketException, ConnectionError) as error:
        sys.exit(f"Lost the connection to OBS or BakkesMod: {error}")


def record(match: Match, replay_path: Path, renders_dir: Path, playback: Playback,
           rocket_league: RocketLeague, obs: ObsRecorder) -> Render:
    partial_dir = renders_dir / PARTIAL_DIR_NAME
    rocket_league.ensure_plugin()
    rocket_league.exit_replay()
    obs.prepare(partial_dir, playback.record_fps)

    players = rocket_league.load(replay_path)
    pro, player = choose_pro(match.pro_players, players)
    rocket_league.view(player)
    rocket_league.set_speed(playback.speed)
    game_window.focus()
    obs.wait_for_capture()

    frames_before = obs.frame_stats()
    obs.start()
    with obs.audio_meter() as audio:
        released_at = time.monotonic()
        rocket_league.release()

        def check() -> None:
            if not game_window.is_focused():
                raise SetupError("Rocket League lost focus while recording, which mutes its sound. "
                                 "Leave the PC alone while the renderer records.")
            if not audio.heard and time.monotonic() - released_at > AUDIO_CHECK_SECONDS:
                raise SetupError(f"OBS got no game sound in the first {AUDIO_CHECK_SECONDS} s. "
                                 "Check Rocket League's master and effects volume.")

        game_fps = rocket_league.wait_for_end(check)
    seconds = obs.recorded_seconds()
    recording = obs.stop()
    frames = obs.frame_stats() - frames_before

    video = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
    recording.replace(video)
    return Render(pro, video, seconds, frames, game_fps)


def render(match: Match, replay_path: Path, renders_dir: Path, playback: Playback) -> Render:
    """Record the match's replay. Whatever happens, OBS stops, partial files go and the game leaves the replay."""
    rocket_league = RocketLeague()
    with ObsRecorder() as obs:
        try:
            return record(match, replay_path, renders_dir, playback, rocket_league, obs)
        finally:
            cleanup(obs, rocket_league, renders_dir / PARTIAL_DIR_NAME)


def cleanup(obs: ObsRecorder, rocket_league: RocketLeague, partial_dir: Path) -> None:
    """Best effort: a failure here is reported but must not hide the error that ended the render."""
    steps = (
        ("stop the OBS recording", obs.abort),
        ("delete partial recordings", lambda: clear_folder(partial_dir)),
        ("leave the replay", rocket_league.exit_replay),
    )
    for description, step in steps:
        try:
            step()
        except Exception as error:
            print(f"Warning:  could not {description}: {error}", file=sys.stderr)


def main() -> None:
    load_dotenv(ENV_FILE)
    # The renderer runs on the host, so it reaches the DB on its published port.
    os.environ.setdefault("POSTGRES_HOST", "127.0.0.1")
    if not os.getenv("POSTGRES_PORT"):
        os.environ["POSTGRES_PORT"] = require_env("POSTGRES_HOST_PORT")
    replays_dir = resolve_dir("REPLAYS_HOST_DIR", DEFAULT_REPLAYS_DIR)
    renders_dir = resolve_dir("RENDERS_HOST_DIR", DEFAULT_RENDERS_DIR)
    playback = Playback(choice_setting("RENDER_SPEED", SPEEDS), choice_setting("VIDEO_FPS", VIDEO_FPS_CHOICES))

    with exit_on_error(), exit_on_setup_error():
        partial_dir = renders_dir / PARTIAL_DIR_NAME
        partial_dir.mkdir(parents=True, exist_ok=True)
        clear_folder(partial_dir)
        check_free_space(renders_dir)

        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.DOWNLOADED) as match:
            if match is None:
                print("No downloaded matches to render.")
                return

            replay_path = replays_dir / f"{match.ballchasing_id}.replay"
            if not replay_path.is_file():
                raise SetupError(f"Replay file not found: {replay_path}. Check REPLAYS_HOST_DIR, "
                                 f"or set match {match.id} back to 'ready' to download it again.")
            failure = None
            started = time.monotonic()
            try:
                result = render(match, replay_path, renders_dir, playback)
            except ReplayRejected as error:
                failure = f"Render rejected: {error}"
                matches.mark_failed(match.id, failure)
            except ReplayFailed as error:
                attempts = matches.add_render_attempt(match.id)
                failure = f"Render attempt {attempts} of {MAX_RENDER_ATTEMPTS} failed: {error}"
                if attempts >= MAX_RENDER_ATTEMPTS:
                    matches.mark_failed(match.id, f"Render failed after {attempts} attempts: {error}")
            else:
                matches.mark_rendered(match.id, result.pro, playback.speed)

        if failure:
            sys.exit(f"Match {match.ballchasing_id}: {failure}")
        print(f"Match:    {match.ballchasing_id}")
        print(f"Pro:      {result.pro.describe()}")
        print(f"Video:    {result.video} ({result.video.stat().st_size:,} bytes)")
        print(f"Speed:    {playback.speed}x, recorded at {playback.record_fps} fps for a {playback.video_fps} fps video")
        print(f"Length:   {result.seconds:.0f} s recorded, {result.seconds * playback.speed:.0f} s of replay")
        print(f"Skipped:  {result.frames.render_skipped} of {result.frames.rendered} rendered frames, "
              f"{result.frames.encode_skipped} of {result.frames.encoded} encoded frames")
        print_game_fps(result.game_fps, playback.record_fps)
        print(f"Run time: {time.monotonic() - started:.0f} s")


def print_game_fps(game_fps: tuple[float, ...], record_fps: int) -> None:
    if not game_fps:
        return
    print(f"Game fps: {sum(game_fps) / len(game_fps):.0f} average, {min(game_fps):.0f} lowest")
    if min(game_fps) < record_fps * GAME_FPS_TOLERANCE:
        print(f"Warning:  Rocket League drew fewer than the {record_fps} fps OBS records, so the video repeats "
              "frames. Raise its frame rate cap, or lower RENDER_SPEED or VIDEO_FPS.")


if __name__ == "__main__":
    main()
