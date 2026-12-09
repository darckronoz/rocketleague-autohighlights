"""Draw the HUD, the intro and the outro on rendered videos with ffmpeg."""

import contextlib
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.media import VideoInfo, failure
from autohighlights_common.settings import EditorSettings

# printf-style name of an overlay's frames, numbered from 0.
FRAME_NAME = "%05d.png"


class EditFailed(Exception):
    """The match cannot be edited. The message says why."""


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


def run_with_input(command: list[str], chunks: Iterable[bytes]) -> None:
    """Run `command`, writing `chunks` to its standard input as it reads them. Its error output goes to a file, so a
    full pipe can never block it."""
    with tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr)
        try:
            for chunk in chunks:
                process.stdin.write(chunk)
        except BrokenPipeError:
            # It stopped reading: done with the input, or failed, which its exit code tells.
            pass
        except BaseException:
            process.kill()
            raise
        finally:
            with contextlib.suppress(BrokenPipeError):
                process.stdin.close()
            process.wait()
        if process.returncode != 0:
            stderr.seek(0)
            raise failure(command, process.returncode, stderr.read().decode(errors="replace"))


def overlay_input(overlay: Overlay, fps: Fraction) -> list[str]:
    return ["-framerate", str(fps), "-i", str(overlay.folder / FRAME_NAME)]


def hud_input(hud: HudStream, fps: Fraction) -> list[str]:
    return ["-f", "rawvideo", "-pix_fmt", "rgba", "-video_size", f"{hud.box.width}x{hud.box.height}",
            "-framerate", str(fps), "-i", "pipe:0"]


def add_overlays(source: Path, info: VideoInfo, hud: HudStream, intro: Overlay, outro: Overlay, dest: Path,
                 settings: EditorSettings) -> None:
    """Write `source` to `dest` with `hud` drawn over the gameplay and `intro` over its start, then an end card: its
    last frame held for as long as `outro` lasts, with `outro` drawn over it. The HUD fades in as the intro ends and
    out as the end card starts. The game sound fades out before the end card, which is silent, so it starts without a
    cut. The fades, the encoding and the sound's bitrate are the editor's `settings`.
    """
    end = info.seconds
    total = end + outro.seconds
    # The overlays are RGBA. The renders are BT.709 (OBS's default), so the overlays are converted with that matrix
    # too, or their colours would shift.
    to_video_colours = "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p"
    hud_fade, audio_fade = settings.hud_fade_seconds, settings.audio_fade_seconds
    fade = f"d={hud_fade}:alpha=1"
    graph = ";".join([
        f"[0:v]tpad=stop_mode=clone:stop_duration={outro.seconds:.6f}[held]",
        # The HUD's last frame stays long enough to fade out over the end card.
        f"[3:v]tpad=stop_mode=clone:stop_duration={2 * hud_fade},{to_video_colours},"
        f"fade=t=in:st={max(intro.seconds - hud_fade, 0):.6f}:{fade},fade=t=out:st={end:.6f}:{fade}[hud]",
        f"[1:v]{to_video_colours}[intro]",
        f"[2:v]{to_video_colours},setpts=PTS+{end:.6f}/TB[outro]",
        f"[held][hud]overlay=x={hud.box.x}:y={hud.box.y}:eof_action=pass[hudded]",
        "[hudded][intro]overlay=eof_action=pass[introduced]",
        "[introduced][outro]overlay=eof_action=pass[v]",
        f"[0:a]afade=t=out:st={max(end - audio_fade, 0):.6f}:d={audio_fade},"
        f"apad=whole_dur={total:.6f},atrim=end={total:.6f}[a]",
    ])
    run_with_input([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-i", str(source), *overlay_input(intro, info.fps), *overlay_input(outro, info.fps), *hud_input(hud, info.fps),
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", f"{settings.audio_bitrate_kbps}k",
        "-movflags", "+faststart", "-f", "mp4", str(dest),
    ], hud.frames)
