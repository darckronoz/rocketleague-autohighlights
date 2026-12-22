"""Make a vertical short with ffmpeg from plays cut out of the matches' renders, and check the file it makes.

The short is the plays one after the other, with hard cuts. Each play is cut from its render on the short's frame grid
and encoded again, so it starts and ends on the exact frame its pick says, and its sound is made exactly as long as
its picture, so the two stay together after every cut. The sound fades in and out at each play's edges.

The whole short has one layout: the gameplay, uncropped and sharp, across the middle of the portrait frame, over a
blurred copy of itself that fills the frame, with the label on top.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.highlights import ShortMedia
from autohighlights_common.media import MediaDetails, probe_details, run
from autohighlights_common.settings import ShortsSettings

from media import TO_VIDEO_COLOURS

# The background is blurred at this fraction of the short's size, which is quicker and blurs as much.
BACKGROUND_SCALE = 4
BACKGROUND_BLUR_SIGMA = 12
# Read past each play's end, so its last frame is never short of input.
READ_AHEAD_SECONDS = 1
# The most an AAC frame holds, in samples: the sound may end up to one past the picture.
AAC_FRAME_SAMPLES = 1024


class ShortCheckFailed(Exception):
    """The short's file isn't what it should be. The message says what's wrong."""


@dataclass(frozen=True)
class PlayCut:
    """A play to cut from `render`: `frames` frames of the short, from frame `start` of the short's frame grid."""

    render: Path
    start: int
    frames: int


def render_short(plays: Sequence[PlayCut], label: Path | None, dest: Path, fps: Fraction,
                 settings: ShortsSettings) -> None:
    """Write the short made of `plays`, at `fps`, to the MP4 `dest`, with `label`, a transparent picture of the short's
    size, over it. Raises MediaError if ffmpeg fails."""
    inputs, graph = [], []
    for index, play in enumerate(plays):
        seconds = Fraction(play.frames) / fps
        fade = min(Fraction(settings.audio_fade_seconds), seconds / 2)
        inputs += ["-ss", _seconds(play.start / fps), "-t", _seconds(seconds + READ_AHEAD_SECONDS),
                   "-i", str(play.render)]
        graph += [
            f"[{index}:v]setpts=PTS-STARTPTS,fps={fps},trim=end_frame={play.frames},setpts=PTS-STARTPTS[v{index}]",
            f"[{index}:a]asetpts=PTS-STARTPTS,atrim=end={_seconds(seconds)},apad=whole_dur={_seconds(seconds)},"
            f"afade=t=in:d={_seconds(fade)},afade=t=out:st={_seconds(seconds - fade)}:d={_seconds(fade)}[a{index}]",
        ]
    segments = "".join(f"[v{index}][a{index}]" for index in range(len(plays)))
    width, height = settings.width, settings.height
    graph += [
        f"{segments}concat=n={len(plays)}:v=1:a=1[gameplay][sound]",
        "[gameplay]split[sharp][wide]",
        # The middle of the gameplay at the short's shape, blurred, fills the frame.
        f"[wide]crop=w=trunc(ih*{width}/{height}/2)*2:h=ih,"
        f"scale={width // BACKGROUND_SCALE}:{height // BACKGROUND_SCALE},gblur=sigma={BACKGROUND_BLUR_SIGMA},"
        f"scale={width}:{height}[blurred]",
        f"[sharp]scale={width}:-2:flags=lanczos[fitted]",
        "[blurred][fitted]overlay=x=0:y=(main_h-overlay_h)/2[laid]",
    ]
    if label:
        inputs += ["-i", str(label)]
        graph += [f"[{len(plays)}:v]{TO_VIDEO_COLOURS}[label]", "[laid][label]overlay=x=0:y=0[labelled]"]
    shown = "[labelled]" if label else "[laid]"
    graph.append(f"{shown}format=yuv420p[picture]")
    run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(graph), "-map", "[picture]", "-map", "[sound]",
        "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf), "-pix_fmt", "yuv420p",
        "-fps_mode", "cfr", "-r", str(fps),
        "-c:a", "aac", "-b:a", f"{settings.audio_bitrate_kbps}k",
        "-movflags", "+faststart", "-f", "mp4", str(dest),
    ])


def check_short(path: Path, frames: int, fps: Fraction, settings: ShortsSettings) -> ShortMedia:
    """What the short at `path`, `frames` frames long at `fps`, is like, once checked against what it should be: its
    size, codecs and frame rate, a picture exactly as long as planned and sound as long as it, both from the start,
    and from `min_seconds` to `max_seconds` long. Raises ShortCheckFailed with every problem found, and MediaError if
    ffprobe can't read it."""
    details = probe_details(path)
    problems = _problems(details, Fraction(frames) / fps, fps, settings)
    if problems:
        raise ShortCheckFailed(f"The short {path.name} is not as made: {'; '.join(problems)}.")
    return ShortMedia(details.video.width, details.video.height, float(fps), details.seconds, details.size_bytes)


def _problems(details: MediaDetails, seconds: Fraction, fps: Fraction, settings: ShortsSettings) -> list[str]:
    video, audio = details.video, details.audio
    half_frame = 1 / (2 * fps)
    problems = []
    if (video.width, video.height) != (settings.width, settings.height):
        problems.append(f"it is {video.width}x{video.height}, not {settings.width}x{settings.height}")
    if (video.codec, video.pixel_format) != ("h264", "yuv420p"):
        problems.append(f"its picture is {video.codec} {video.pixel_format}, not h264 yuv420p")
    if video.frame_rate != fps or video.average_frame_rate != fps:
        problems.append(f"its frame rate is {video.frame_rate} (average {video.average_frame_rate}), not {fps}")
    if abs(video.seconds - seconds) > half_frame or abs(video.start_seconds) > half_frame:
        problems.append(f"its picture lasts {video.seconds:.3f} s from {video.start_seconds:.3f} s, not "
                        f"{float(seconds):.3f} s from 0")
    lengths = [("the picture", video.seconds), ("the file", details.seconds)]
    if audio is None:
        problems.append("it has no sound")
    else:
        if audio.codec != "aac":
            problems.append(f"its sound is {audio.codec}, not aac")
        longest = seconds + Fraction(AAC_FRAME_SAMPLES, audio.sample_rate)
        if not seconds - half_frame <= audio.seconds <= longest or abs(audio.start_seconds) > half_frame:
            problems.append(f"its sound lasts {audio.seconds:.3f} s from {audio.start_seconds:.3f} s, not as long as "
                            f"its picture from 0")
        lengths.append(("the sound", audio.seconds))
    problems += [f"{what} lasts {length:.3f} s, out of {settings.min_seconds} to {settings.max_seconds} s"
                 for what, length in lengths if not settings.min_seconds <= length <= settings.max_seconds]
    return problems


def _seconds(value: Fraction | float) -> str:
    """A time for ffmpeg, to the microsecond."""
    return f"{float(value):.6f}"
