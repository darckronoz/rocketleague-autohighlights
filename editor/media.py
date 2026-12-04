"""Read rendered videos with ffprobe and draw the intro and outro on them with ffmpeg."""

import json
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

# libx264 quality. At 2560x1440 60 fps, CRF 20 gave 50 to 80 Mbps depending on the arena, well above YouTube's
# recommended upload bitrate, and encodes at about the video's own speed with the medium preset. CRF 18 gave about 45%
# more for no visible gain.
VIDEO_CRF = "20"
VIDEO_PRESET = "medium"
AUDIO_BITRATE = "192k"
# The game sound fades out over the last moment of gameplay, so the end card starts silent without a cut.
AUDIO_FADE_SECONDS = 0.5
# printf-style name of an overlay's frames, numbered from 0.
FRAME_NAME = "%05d.png"
STDERR_TAIL_LINES = 5


class EditFailed(Exception):
    """ffmpeg could not read or write the video, or the match cannot be edited. The message says why."""


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    fps: Fraction
    width: int
    height: int


@dataclass(frozen=True)
class Box:
    """A rectangle of the video, in pixels."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class HudStream:
    """Raw RGBA frames of `box`'s size, one per video frame, to draw at `box`."""

    box: Box
    frames: Iterable[bytes]


@dataclass(frozen=True)
class Overlay:
    """A transparent animation: one FRAME_NAME PNG per video frame in `folder`."""

    folder: Path
    seconds: float


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
        raise EditFailed(f"{command[0]} exited with code {result.returncode}: {tail}")
    return result.stdout


def probe(video: Path) -> VideoInfo:
    output = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,width,height,duration:format=duration", "-of", "json", str(video),
    ])
    info = json.loads(output)
    if not info.get("streams"):
        raise EditFailed(f"{video.name} has no video stream.")
    stream = info["streams"][0]
    # A fragmented MP4 has no duration on its streams, only on the file.
    seconds = stream.get("duration") or info["format"]["duration"]
    return VideoInfo(float(seconds), Fraction(stream["avg_frame_rate"]), int(stream["width"]), int(stream["height"]))


def overlay_input(overlay: Overlay, fps: Fraction) -> list[str]:
    return ["-framerate", str(fps), "-i", str(overlay.folder / FRAME_NAME)]


def add_intro_and_outro(source: Path, info: VideoInfo, intro: Overlay, outro: Overlay, dest: Path) -> None:
    """Write `source` to `dest` with `intro` drawn over its start, then an end card: its last frame held for as long
    as `outro` lasts, with `outro` drawn over it. The game sound fades out as the end card starts, which is silent.
    """
    end = info.seconds
    total = end + outro.seconds
    # The overlays are RGBA. The renders are BT.709 (OBS's default), so the overlays are converted with that matrix
    # too, or their colours would shift.
    to_video_colours = "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p"
    graph = ";".join([
        f"[0:v]tpad=stop_mode=clone:stop_duration={outro.seconds:.6f}[held]",
        f"[1:v]{to_video_colours}[intro]",
        f"[2:v]{to_video_colours},setpts=PTS+{end:.6f}/TB[outro]",
        "[held][intro]overlay=eof_action=pass[introduced]",
        "[introduced][outro]overlay=eof_action=pass[v]",
        f"[0:a]afade=t=out:st={max(end - AUDIO_FADE_SECONDS, 0):.6f}:d={AUDIO_FADE_SECONDS},"
        f"apad=whole_dur={total:.6f},atrim=end={total:.6f}[a]",
    ])
    run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-i", str(source), *overlay_input(intro, info.fps), *overlay_input(outro, info.fps),
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", VIDEO_PRESET, "-crf", VIDEO_CRF, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", AUDIO_BITRATE,
        "-movflags", "+faststart", "-f", "mp4", str(dest),
    ])
