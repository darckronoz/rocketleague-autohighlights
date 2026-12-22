"""Draw the HUD, the intros and the outro on rendered videos with ffmpeg, and join them."""

import contextlib
import subprocess
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.matches import Match
from autohighlights_common.media import VideoInfo, failure, run
from autohighlights_common.settings import EditorSettings

# printf-style name of an overlay's frames, numbered from 0.
FRAME_NAME = "%05d.png"
# An RGBA overlay as video colours. The renders are BT.709 (OBS's default), so the overlays are converted with that
# matrix too, or their colours would shift.
TO_VIDEO_COLOURS = "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p"


class EditFailed(Exception):
    """The match cannot be edited. The message says why."""


@dataclass(frozen=True)
class Render:
    """A match's files from the renderer."""

    match: Match
    video: Path
    boost: Path
    info: VideoInfo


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


def add_overlays(source: Path, info: VideoInfo, hud: HudStream, intro: Overlay, outro: Overlay | None, dest: Path,
                 settings: EditorSettings) -> None:
    """Write `source` to `dest` with `hud` drawn over the gameplay and `intro` over its start. With an `outro`, an end
    card follows: its last frame held for as long as `outro` lasts, with `outro` drawn over it. The HUD fades in as the
    intro ends, and out as the end card starts. The game sound fades out at the end of the gameplay, and the end card
    is silent, so whatever follows starts without a cut. The fades and the encoding are the editor's `settings`.

    `dest` is a part of a video, for `join`: a MOV, with its sound not compressed yet.
    """
    end = info.seconds
    total = end + (outro.seconds if outro else 0)
    hud_fade, audio_fade = settings.hud_fade_seconds, settings.audio_fade_seconds
    fade = f"d={hud_fade}:alpha=1"
    fade_in = f"fade=t=in:st={max(intro.seconds - hud_fade, 0):.6f}:{fade}"
    sound = f"afade=t=out:st={max(end - audio_fade, 0):.6f}:d={audio_fade},apad=whole_dur={total:.6f},atrim=end={total:.6f}"
    if outro:
        graph = [
            f"[0:v]tpad=stop_mode=clone:stop_duration={outro.seconds:.6f}[held]",
            # The HUD's last frame stays long enough to fade out over the end card.
            f"[2:v]tpad=stop_mode=clone:stop_duration={2 * hud_fade},{TO_VIDEO_COLOURS},{fade_in},"
            f"fade=t=out:st={end:.6f}:{fade}[hud]",
            f"[held][hud]overlay=x={hud.box.x}:y={hud.box.y}:eof_action=pass[hudded]",
            f"[3:v]{TO_VIDEO_COLOURS},setpts=PTS+{end:.6f}/TB[outro]",
            "[hudded][outro]overlay=eof_action=pass[outroed]",
        ]
        shown = "[outroed]"
    else:
        graph = [
            f"[2:v]{TO_VIDEO_COLOURS},{fade_in}[hud]",
            f"[0:v][hud]overlay=x={hud.box.x}:y={hud.box.y}:eof_action=pass[hudded]",
        ]
        shown = "[hudded]"
    graph += [
        f"[1:v]{TO_VIDEO_COLOURS}[intro]",
        f"{shown}[intro]overlay=eof_action=pass[v]",
        f"[0:a]{sound}[a]",
    ]
    run_with_input([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-i", str(source), *overlay_input(intro, info.fps), *hud_input(hud, info.fps),
        *(overlay_input(outro, info.fps) if outro else []),
        "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
        # stitchable: every part gets the same headers, which joining them without encoding them again needs.
        "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf), "-pix_fmt", "yuv420p",
        "-x264-params", "stitchable=1", "-c:a", "pcm_s16le", "-f", "mov", str(dest),
    ], hud.frames)


def join(parts: Sequence[Path], dest: Path, settings: EditorSettings) -> None:
    """Write `parts`, which `add_overlays` made in one folder, one after the other to the MP4 `dest`. The video is
    copied as it is. The sound is compressed here, once and as a whole, so it has no clicks or gaps at the joins."""
    playlist = parts[0].parent / "parts.txt"
    playlist.write_text("".join(f"file '{part.name}'\n" for part in parts), encoding="utf-8")
    run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-i", str(playlist), "-map", "0:v", "-map", "0:a",
        "-c:v", "copy", "-c:a", "aac", "-b:a", f"{settings.audio_bitrate_kbps}k",
        "-movflags", "+faststart", "-f", "mp4", str(dest),
    ])
