"""Record the replay of the oldest downloaded match from a pro player's view, and mark the match as rendered.

Runs with Windows Python: it drives Rocket League (BakkesMod rcon) and OBS, which only listen on the Windows localhost.
"""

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

from autohighlights_common.jobs import (
    JobExit,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    resolve_host_dir,
    use_published_db,
)
from autohighlights_common.matches import Match, MatchFolder, MatchPlayer, MatchRepository, MatchStatus, ProPlayer

import game_window
from bakkesmod import RocketLeague
from boost import BOOST_SUFFIX, video_boost_csv
from errors import ReplayFailed, ReplayRejected, SetupError
from obs import FPS, FrameStats, ObsRecorder
from players import choose_pro, match_players
from pov import POV_SUFFIX, video_pov_csv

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
# Below this share of the recording fps, the game drew too few frames and OBS had to repeat some.
GAME_FPS_TOLERANCE = 0.95


@dataclass(frozen=True)
class Render:
    pro: ProPlayer
    players: tuple[MatchPlayer, ...]
    video: Path
    boost: Path
    pov: Path
    seconds: float
    frames: FrameStats
    game_fps: tuple[float, ...]


def check_free_space(folder: Path) -> None:
    free = shutil.disk_usage(folder).free
    if free < MIN_FREE_DISK_BYTES:
        exit_job(JobExit.SETUP, f"Only {free / 1024**3:.1f} GB free in {folder}. "
                                f"The renderer needs {MIN_FREE_DISK_BYTES // 1024**3} GB.")


def clear_folder(folder: Path) -> None:
    for path in folder.iterdir():
        if path.is_file():
            path.unlink()


@contextmanager
def exit_on_setup_error() -> Iterator[None]:
    """Turn a game, BakkesMod or OBS that is not ready into a one-line message and the NEEDS_USER exit code: someone
    at the PC has to fix it before the match can render."""
    try:
        yield
    except SetupError as error:
        exit_job(JobExit.NEEDS_USER, str(error))
    except OBSSDKError as error:
        exit_job(JobExit.NEEDS_USER, f"OBS request failed: {error}")
    except (websocket.WebSocketException, ConnectionError) as error:
        exit_job(JobExit.NEEDS_USER, f"Lost the connection to OBS or BakkesMod: {error}")


def record(match: Match, replay_path: Path, renders_dir: Path, rocket_league: RocketLeague, obs: ObsRecorder) -> Render:
    partial_dir = renders_dir / PARTIAL_DIR_NAME
    rocket_league.ensure_plugin()
    rocket_league.exit_replay()
    obs.prepare(partial_dir)

    players = rocket_league.load(replay_path)
    pro, player = choose_pro(match.pro_players, players)
    rocket_league.view(player)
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
    # The logs are timed back from here, where the video ends.
    stopped_at = time.time()
    recording = obs.stop()
    frames = obs.frame_stats() - frames_before
    # Leaving the replay closes the boost and POV logs.
    rocket_league.exit_replay()
    partial_boost = partial_dir / f"{match.ballchasing_id}{BOOST_SUFFIX}"
    partial_boost.write_text(video_boost_csv(rocket_league.boost_log(), players, stopped_at), encoding="utf-8")
    partial_pov = partial_dir / f"{match.ballchasing_id}{POV_SUFFIX}"
    partial_pov.write_text(video_pov_csv(rocket_league.pov_log(), stopped_at), encoding="utf-8")

    video = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
    boost = renders_dir / partial_boost.name
    pov = renders_dir / partial_pov.name
    partial_boost.replace(boost)
    partial_pov.replace(pov)
    recording.replace(video)
    return Render(pro, match_players(players, player), video, boost, pov, seconds, frames, game_fps)


def render(match: Match, replay_path: Path, renders_dir: Path) -> Render:
    """Record the match's replay. Whatever happens, OBS stops, partial files go and the game leaves the replay."""
    rocket_league = RocketLeague()
    with ObsRecorder() as obs:
        try:
            return record(match, replay_path, renders_dir, rocket_league, obs)
        finally:
            cleanup(obs, rocket_league, renders_dir / PARTIAL_DIR_NAME)


def check_ready(renders_dir: Path, partial_dir: Path) -> None:
    """Make sure a render could start: enough free space, the DB, BakkesMod rcon, the AutoHighlights plugin's version
    in Rocket League, and OBS ready to record the game, which switches OBS to the renderer's profile and scene as a
    render does. Deletes no file and loads no replay."""
    check_free_space(renders_dir)
    MatchRepository.check_connection()
    rocket_league = RocketLeague()
    rocket_league.check_rcon()
    rocket_league.ensure_plugin()
    with ObsRecorder() as obs:
        obs.prepare(partial_dir)
    print("Ready:    the DB accepts the settings, the disk has room, and Rocket League with the AutoHighlights plugin "
          "and OBS are ready to record.")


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
    check = parse_job_arguments(__doc__).check
    load_dotenv(ENV_FILE)
    use_published_db()
    replays_dir = resolve_host_dir("REPLAYS_HOST_DIR", DEFAULT_REPLAYS_DIR, RENDERER_DIR)
    renders_dir = resolve_host_dir("RENDERS_HOST_DIR", DEFAULT_RENDERS_DIR, RENDERER_DIR)

    with exit_on_error(), exit_on_setup_error():
        partial_dir = renders_dir / PARTIAL_DIR_NAME
        partial_dir.mkdir(parents=True, exist_ok=True)
        if check:
            check_ready(renders_dir, partial_dir)
            return
        clear_folder(partial_dir)
        check_free_space(renders_dir)

        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.DOWNLOADED) as match:
            if match is None:
                print("No downloaded matches to render.")
                return

            replay_path = replays_dir / f"{match.ballchasing_id}.replay"
            if not replay_path.is_file():
                exit_job(JobExit.SETUP, f"Replay file not found: {replay_path}. Check REPLAYS_HOST_DIR, "
                                        f"or set match {match.id} back to 'ready' to download it again.")
            failure = None
            started = time.monotonic()
            try:
                result = render(match, replay_path, renders_dir)
            except ReplayRejected as error:
                failure = f"Render rejected: {error}"
                matches.mark_failed(match.id, failure)
            except ReplayFailed as error:
                attempts = matches.add_render_attempt(match.id)
                failure = f"Render attempt {attempts} of {MAX_RENDER_ATTEMPTS} failed: {error}"
                if attempts >= MAX_RENDER_ATTEMPTS:
                    matches.mark_failed(match.id, f"Render failed after {attempts} attempts: {error}")
            else:
                renders = [result.video.name, result.boost.name, result.pov.name]
                matches.add_files(match.id, MatchFolder.RENDERS, renders)
                matches.mark_rendered(match.id, result.pro, result.players)

        if failure:
            sys.exit(f"Match {match.ballchasing_id}: {failure}")
        print(f"Match:    {match.ballchasing_id}")
        print(f"Pro:      {result.pro.describe()}")
        print(f"Video:    {result.video} ({result.video.stat().st_size:,} bytes)")
        print(f"Boost:    {result.boost}")
        print(f"POV log:  {result.pov}")
        print(f"Length:   {result.seconds:.0f} s")
        print(f"Skipped:  {result.frames.render_skipped} of {result.frames.rendered} rendered frames, "
              f"{result.frames.encode_skipped} of {result.frames.encoded} encoded frames")
        print_game_fps(result.game_fps)
        print(f"Run time: {time.monotonic() - started:.0f} s")


def print_game_fps(game_fps: tuple[float, ...]) -> None:
    if not game_fps:
        return
    print(f"Game fps: {sum(game_fps) / len(game_fps):.0f} average, {min(game_fps):.0f} lowest")
    if min(game_fps) < FPS * GAME_FPS_TOLERANCE:
        print(f"Warning:  Rocket League drew fewer than the {FPS} fps OBS records, so the video repeats frames. "
              "Raise its frame rate cap.")


if __name__ == "__main__":
    main()
