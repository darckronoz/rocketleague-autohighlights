"""Record goals of a replay as segments, and measure it, for the study of issue #44. Never touches the DB.

study_segments.py <output folder> <replay file> <goal number>[,<goal number>...] [<way>,...]
"""

import json
import os
import shutil
import sys
import time
import tomllib
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from autohighlights_common.settings import RendererSettings

from bakkesmod import CARS_LOG_FILE, RocketLeague
from events import match_scorer
from obs import ObsRecorder
from segments import goal_segment, record_segment

SETTINGS_FILE = Path(__file__).resolve().parent.parent / "settings.toml"
# Name: seconds before the goal, after it, and before it in slow motion.
WAYS = {"player": (27.0, 2.9, None), "replay3": (3.0, 2.9, 1.0), "replay5": (5.0, 2.9, 1.0)}


def timed(times: dict[str, float], name: str, step: Callable):
    started = time.monotonic()
    result = step()
    times[name] = round(time.monotonic() - started, 2)
    return result


def main() -> None:
    out, replay_file = Path(sys.argv[1]), Path(sys.argv[2])
    numbers = [int(number) for number in sys.argv[3].split(",")]
    ways = sys.argv[4].split(",") if len(sys.argv) > 4 else list(WAYS)
    settings = RendererSettings(**tomllib.loads(SETTINGS_FILE.read_text(encoding="utf-8"))["renderer"])
    out.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(out).free < settings.min_free_disk_bytes:
        sys.exit("Not enough free disk space.")
    partial = out / ".partial"
    partial.mkdir(exist_ok=True)
    rocket_league = RocketLeague()
    with ObsRecorder(settings.video_width, settings.video_height, settings.fps) as obs:
        try:
            rocket_league.ensure_plugin()
            rocket_league.exit_replay()
            times: dict[str, float] = {}
            timed(times, "prepare_obs", lambda: obs.prepare(partial))
            replay = timed(times, "load", lambda: rocket_league.load(replay_file))
            print(times, "start", replay.start_seconds, flush=True)
            for number in numbers:
                goal = replay.goals.goals[number - 1]
                scorer = match_scorer(goal, replay.players, replay.goals.uncertain_teams()).player
                goal_seconds = rocket_league.seek(goal.frame)
                for name in ways:
                    before, after, slow_before = WAYS[name]
                    segment = goal_segment(goal_seconds, before, after, replay.start_seconds, slow_before)
                    show = (lambda: rocket_league.view(scorer)) if name == "player" else rocket_league.director
                    started = time.monotonic()
                    clip = record_segment(rocket_league, obs, segment, goal.frame, show, settings)
                    total = time.monotonic() - started
                    stem = f"{replay_file.stem[:8]}-g{number}-{name}"
                    video = out / f"{stem}.mp4"
                    clip.video.replace(video)
                    shutil.copyfile(CARS_LOG_FILE, out / f"{stem}.cars.csv")
                    result = {
                        "clip": stem, "load": times["load"], "scorer": scorer.name, "scorer_key": scorer.key,
                        "goal_frame": goal.frame, "goal_replay_seconds": round(goal_seconds, 3),
                        "segment": asdict(segment), "video_seconds": clip.seconds,
                        "overhead_seconds": round(total - clip.seconds, 2), "goal": asdict(clip.goal), "still_seconds": clip.still_seconds,
                        "first_frame": clip.ticks[0].frame, "bytes": video.stat().st_size,
                        "frames": asdict(clip.frames),
                        "game_fps": [round(min(clip.game_fps)), round(sum(clip.game_fps) / len(clip.game_fps))],
                    }
                    (out / f"{stem}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
                    print(json.dumps(result), flush=True)
        finally:
            obs.abort()
            rocket_league.exit_replay()


if __name__ == "__main__":
    main()
