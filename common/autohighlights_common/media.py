"""Read and write videos with ffmpeg and ffprobe, which must be on the PATH."""

import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

STDERR_TAIL_LINES = 5


class MediaError(Exception):
    """ffmpeg or ffprobe could not read or write a video. The message ends with the end of its error output."""


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    fps: Fraction
    width: int
    height: int


def failure(command: list[str], returncode: int, stderr: str) -> MediaError:
    tail = "\n".join(stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
    return MediaError(f"{command[0]} exited with code {returncode}: {tail}")


def run(command: list[str]) -> str:
    """Run `command` and return its output. Raises MediaError if it fails."""
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise failure(command, result.returncode, result.stderr)
    return result.stdout


def probe(video: Path) -> VideoInfo:
    output = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,width,height,duration:format=duration", "-of", "json", str(video),
    ])
    info = json.loads(output)
    if not info.get("streams"):
        raise MediaError(f"{video.name} has no video stream.")
    stream = info["streams"][0]
    # A fragmented MP4 has no duration on its streams, only on the file.
    seconds = stream.get("duration") or info["format"]["duration"]
    return VideoInfo(float(seconds), Fraction(stream["avg_frame_rate"]), int(stream["width"]), int(stream["height"]))
