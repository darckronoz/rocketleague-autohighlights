"""Read and write videos with ffmpeg and ffprobe, which must be on the PATH."""

import errno
import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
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


@dataclass(frozen=True)
class VideoStream:
    """A file's video stream. `frame_rate` is its base rate and `average_frame_rate` the rate its frames really
    average: the two are equal at a constant frame rate."""

    codec: str
    pixel_format: str
    width: int
    height: int
    frame_rate: Fraction
    average_frame_rate: Fraction
    start_seconds: float
    seconds: float


@dataclass(frozen=True)
class AudioStream:
    codec: str
    sample_rate: int
    start_seconds: float
    seconds: float


@dataclass(frozen=True)
class MediaDetails:
    """What a file is made of: its first video stream and first audio stream, and its own length and size."""

    video: VideoStream
    audio: AudioStream | None
    seconds: float
    size_bytes: int


def failure(command: list[str], returncode: int, stderr: str) -> MediaError:
    tail = "\n".join(stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
    ending = f": {tail}" if tail else "."
    return MediaError(f"{command[0]} exited with code {returncode}{ending}", returncode, stderr)


def machine_fault(error: MediaError) -> JobExit | None:
    """How to exit if ffmpeg or ffprobe failed because of the machine, not the video: TEMPORARY if it was stopped by
    a signal, such as when memory runs out, SETUP if the disk is full. None if the video is at fault."""
    if error.returncode is not None and error.returncode < 0:
        return JobExit.TEMPORARY
    if DISK_FULL in error.stderr:
        return JobExit.SETUP
    return None


def exit_unless_match_fault(error: MediaError) -> None:
    """Exit without failing the match if ffmpeg or ffprobe failed because of the machine, not the video (see
    `machine_fault`). Returns if the video is at fault."""
    if (code := machine_fault(error)) is not None:
        exit_job(code, str(error))


def run(command: list[str]) -> str:
    """Run `command` and return its output. Raises MediaError if it fails."""
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise failure(command, result.returncode, result.stderr)
    return result.stdout


def probe(video: Path) -> VideoInfo:
    what = "the length, frame rate and size"
    info = _ffprobe(video, what, "-select_streams", "v:0",
                    "-show_entries", "stream=avg_frame_rate,width,height,duration:format=duration")
    with _reading(video, what):
        streams = info.get("streams")
        if not streams:
            raise MediaError(f"{video.name} has no video stream.")
        stream = streams[0]
        result = VideoInfo(_stream_seconds(stream, info), Fraction(stream["avg_frame_rate"]), int(stream["width"]),
                           int(stream["height"]))
    if min(result.seconds, result.fps, result.width, result.height) <= 0:
        raise MediaError(f"ffprobe reports a length, frame rate or size of 0 or less for {video.name}: {result}.")
    return result


def probe_details(video: Path) -> MediaDetails:
    """What `video` is made of, to check a file the pipeline made. Raises MediaError if ffprobe can't read it, it has
    no video stream, or a length, frame rate, size or sample rate is 0 or less."""
    what = "the streams"
    info = _ffprobe(video, what, "-show_entries",
                    "stream=codec_type,codec_name,pix_fmt,width,height,r_frame_rate,avg_frame_rate,sample_rate,"
                    "start_time,duration:format=duration,size")
    with _reading(video, what):
        streams = info.get("streams")
        by_type = {}
        for stream in streams if isinstance(streams, list) else ():
            by_type.setdefault(stream["codec_type"], stream)
        if "video" not in by_type:
            raise MediaError(f"{video.name} has no video stream.")
        picture, sound = by_type["video"], by_type.get("audio")
        result = MediaDetails(
            VideoStream(picture["codec_name"], picture["pix_fmt"], int(picture["width"]), int(picture["height"]),
                        Fraction(picture["r_frame_rate"]), Fraction(picture["avg_frame_rate"]),
                        float(picture["start_time"]), _stream_seconds(picture, info)),
            AudioStream(sound["codec_name"], int(sound["sample_rate"]), float(sound["start_time"]),
                        _stream_seconds(sound, info)) if sound else None,
            float(info["format"]["duration"]),
            int(info["format"]["size"]),
        )
    video_stream, audio_stream = result.video, result.audio
    positive = [video_stream.width, video_stream.height, video_stream.frame_rate, video_stream.average_frame_rate,
                video_stream.seconds, result.seconds, result.size_bytes]
    if audio_stream:
        positive += [audio_stream.sample_rate, audio_stream.seconds]
    if min(positive) <= 0:
        raise MediaError(f"ffprobe reports a length, frame rate, size or sample rate of 0 or less for {video.name}: "
                         f"{result}.")
    return result


def _ffprobe(video: Path, what: str, *options: str) -> dict:
    """ffprobe's JSON answer about `video` to `options`, which ask for `what`. Raises MediaError if it fails, or its
    answer isn't a JSON object."""
    output = run(["ffprobe", "-v", "error", *options, "-of", "json", str(video)])
    with _reading(video, what):
        info = json.loads(output)
        if not isinstance(info, dict):
            raise TypeError(f"not a JSON object: {output!r}")
    return info


@contextmanager
def _reading(video: Path, what: str) -> Iterator[None]:
    """Raise MediaError, saying ffprobe could not tell `what` of `video`, if the block can't read ffprobe's answer."""
    try:
        yield
    except (ValueError, LookupError, TypeError, AttributeError, ZeroDivisionError) as error:
        raise MediaError(f"ffprobe could not tell {what} of {video.name}: {error!r}") from error


def _stream_seconds(stream: dict, info: dict) -> float:
    """A stream's length. A fragmented MP4 has none on its streams, only on the file."""
    return float(stream.get("duration") or info["format"]["duration"])
