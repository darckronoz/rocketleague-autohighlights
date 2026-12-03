"""Record a replay with OBS: load it, record from its first frame and stop when it ends.

Runs with Windows Python: BakkesMod rcon and the OBS WebSocket only listen on the Windows localhost.
"""

import argparse
import sys
import time
from pathlib import Path

from obsws_python.error import OBSSDKError

from bakkesmod import POLL_INTERVAL_SECONDS, BakkesModError, Rcon, is_fresh, read_status
from load_replay import load_replay, release_replay, resolve_replay_path
from obs import ObsError, ObsRecorder

RECORDINGS_DIR = Path(__file__).resolve().parent.parent / "recordings"
END_MARGIN_FRAMES = 2
NEAR_END_RATIO = 0.95
END_STALL_SECONDS = 3
STUCK_SECONDS = 10
LEFT_REPLAY_SECONDS = 2
STATUS_LOST_SECONDS = 10
MAX_RECORDING_SECONDS = 30 * 60


def wait_for_replay_end() -> None:
    """Block until the replay finishes playing.

    The last frames sometimes stop advancing short of num_frames, so a stall near
    the end also counts as the end. A stall earlier means playback is stuck.
    """
    deadline = time.monotonic() + MAX_RECORDING_SECONDS
    last_frame, last_change = None, time.monotonic()
    last_fresh, left_since = time.monotonic(), None
    while time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
        now = time.monotonic()
        status = read_status()
        if not status or not is_fresh(status):
            if now - last_fresh > STATUS_LOST_SECONDS:
                raise BakkesModError("The plugin status stopped updating. Did the game close?")
            continue
        last_fresh = now

        if not status["in_replay"]:
            left_since = left_since or now
            if now - left_since >= LEFT_REPLAY_SECONDS:
                return
            continue
        left_since = None

        frame, total = status["frame"], status["num_frames"]
        if total > 0 and frame >= total - END_MARGIN_FRAMES:
            return
        if frame != last_frame:
            last_frame, last_change = frame, now
            continue
        stalled = now - last_change
        if total > 0 and frame > total * NEAR_END_RATIO and stalled >= END_STALL_SECONDS:
            return
        if stalled >= STUCK_SECONDS:
            raise BakkesModError(f"Replay playback is stuck at frame {frame} / {total}")
    raise BakkesModError(f"The replay did not end within {MAX_RECORDING_SECONDS // 60} minutes")


def record(obs: ObsRecorder, replay_path: Path) -> None:
    obs.prepare(RECORDINGS_DIR)
    with Rcon() as rcon:
        load_replay(rcon, replay_path, hold=True)
    obs.wait_for_capture()

    stats_before = obs.frame_stats()
    obs.start()
    try:
        # A fresh connection: BakkesMod drops idle rcon connections after a few seconds.
        with Rcon() as rcon:
            release_replay(rcon)
        wait_for_replay_end()
        seconds = obs.recorded_seconds()
    except BaseException:
        obs.abort()
        raise
    recording = obs.stop()
    stats = obs.frame_stats() - stats_before

    destination = RECORDINGS_DIR / f"{replay_path.stem}{recording.suffix}"
    recording.replace(destination)
    print(f"Recording: {destination}")
    print(f"Length:    {seconds:.0f} s")
    print(f"Skipped:   {stats.render_skipped} of {stats.rendered} rendered frames, "
          f"{stats.encode_skipped} of {stats.encoded} encoded frames")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("replay", help="path to the .replay file")
    replay_path = resolve_replay_path(parser.parse_args().replay)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

    try:
        with ObsRecorder() as obs:
            record(obs, replay_path)
    except (BakkesModError, ObsError, OBSSDKError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
