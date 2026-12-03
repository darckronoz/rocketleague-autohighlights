"""Read and change rendered videos with ffmpeg and ffprobe."""

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

AUDIO_BITRATE = "192k"
STDERR_TAIL_LINES = 5


class EditFailed(Exception):
    """ffmpeg could not read or write the video. Its message is the end of ffmpeg's output."""


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    fps: Fraction


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
        raise EditFailed(f"{command[0]} exited with code {result.returncode}: {tail}")
    return result.stdout


def probe(video: Path) -> VideoInfo:
    output = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate:format=duration", "-of", "json", str(video),
    ])
    info = json.loads(output)
    if not info.get("streams"):
        raise EditFailed(f"{video.name} has no video stream.")
    return VideoInfo(float(info["format"]["duration"]), Fraction(info["streams"][0]["avg_frame_rate"]))


def slow_audio_filter(speed: int) -> str:
    """Slow the audio down `speed` times at the same pitch: Rocket League keeps the pitch when a replay plays faster."""
    # One atempo slows the audio down to half speed at most, so slower tempos chain several.
    count = max(1, math.ceil(math.log2(speed)))
    return ",".join([f"atempo={speed ** (-1 / count):.6f}"] * count)


def restore_speed(source: Path, dest: Path, speed: int) -> None:
    """Write `source`, recorded while the replay played `speed` times faster than normal, to `dest` at normal speed.

    The video frames are copied as they are: only their timestamps and the stream's frame rate tag change, so
    a video recorded at 240 fps with the replay at 4x becomes 60 fps. The audio is slowed down and encoded again.
    """
    if speed == 1:
        shutil.copyfile(source, dest)
        return
    # H.264 states its frame rate as a tick rate of two ticks per frame.
    tick_rate = probe(source).fps * 2 / speed
    run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy",
        "-bsf:v", f"setts=pts=PTS*{speed}:dts=DTS*{speed}:duration=DURATION*{speed},"
                  f"h264_metadata=tick_rate={tick_rate.numerator}/{tick_rate.denominator}",
        "-af", slow_audio_filter(speed), "-c:a", "aac", "-b:a", AUDIO_BITRATE,
        "-movflags", "+faststart", "-f", "mp4", str(dest),
    ])
