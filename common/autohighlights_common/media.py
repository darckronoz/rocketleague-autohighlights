"""Read and write videos with ffmpeg and ffprobe, which must be on the PATH."""

import errno
import json
import os
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.jobs import JobExit, exit_job

STDERR_TAIL_LINES = 5
# What ffmpeg prints when it can't write its output because the disk is full.
DISK_FULL = os.strerror(errno.ENOSPC)


class MediaError(Exception):
    """ffmpeg or ffprobe could not read or write a video. The message ends with the end of its error output.

    `returncode` and `stderr` are those of the command that failed, when one did: a negative `returncode` is the
    signal that stopped it.
    """

    def __init__(self, message: str, returncode: int | None = None, stderr: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    fps: Fraction
    width: int
    height: int


def failure(command: list[str], returncode: int, stderr: str) -> MediaError:
    tail = "\n".join(stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
    ending = f": {tail}" if tail else "."
    return MediaError(f"{command[0]} exited with code {returncode}{ending}", returncode, stderr)


def exit_unless_match_fault(error: MediaError) -> None:
    """Exit without failing the match if ffmpeg or ffprobe failed because of the machine, not the video: it was
    stopped by a signal, such as when memory runs out, or the disk is full. Returns if the video is at fault."""
    if error.returncode is not None and error.returncode < 0:
        exit_job(JobExit.TEMPORARY, str(error))
    if DISK_FULL in error.stderr:
        exit_job(JobExit.SETUP, str(error))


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
    try:
        info = json.loads(output)
        streams = info.get("streams")
        if not streams:
            raise MediaError(f"{video.name} has no video stream.")
        stream = streams[0]
        # A fragmented MP4 has no duration on its streams, only on the file.
        seconds = stream.get("duration") or info["format"]["duration"]
        result = VideoInfo(float(seconds), Fraction(stream["avg_frame_rate"]), int(stream["width"]),
                           int(stream["height"]))
    except (ValueError, LookupError, TypeError, AttributeError, ZeroDivisionError) as error:
        raise MediaError(f"ffprobe could not tell the length, frame rate and size of {video.name}: {error!r}") from error
    if min(result.seconds, result.fps, result.width, result.height) <= 0:
        raise MediaError(f"ffprobe reports a length, frame rate or size of 0 or less for {video.name}: {result}.")
    return result
