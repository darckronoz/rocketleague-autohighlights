"""Time the AutoHighlights plugin's logs on the video they were recorded with."""

import csv
import io
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from errors import CaptureProblem

# The first column of a log timed on the video.
SECONDS_TO_END = "seconds_to_end"
# The frames log's first row names the attempt it belongs to, then its header follows.
FRAMES_LOG_ATTEMPT = "attempt"
FRAMES_LOG_HEADER = ["unix_seconds", "frame"]
# Past this gap between two game frames, a replay frame skipped over can't be timed from them: half the 100 ms a goal
# may be off by.
MAX_CROSSING_GAP_SECONDS = 0.05
# A replay frame lasts 1/30 s, so the game shows at most 2 new ones in MAX_CROSSING_GAP_SECONDS. More means the replay
# jumped ahead.
MAX_FRAME_STEP = 3


def read_log(log: str) -> tuple[list[str], list[list[str]]]:
    """The plugin's log as its header and its samples. Each sample starts with its unix time."""
    header, *samples = csv.reader(io.StringIO(log))
    return header, samples


def video_csv(names: Sequence[str], columns: Iterable[int], samples: Iterable[list[str]], stopped_at: float) -> str:
    """The samples as CSV: their time counted back from `stopped_at`, then their `columns`, which the header calls
    `names`.

    `stopped_at` is the unix time OBS was asked to stop recording: the video ends on that moment. Its start is not
    used, because OBS reports it late, by the encoder's delay.
    """
    columns = list(columns)
    timeline = io.StringIO()
    writer = csv.writer(timeline, lineterminator="\n")
    writer.writerow([SECONDS_TO_END, *names])
    for sample in samples:
        writer.writerow([f"{float(sample[0]) - stopped_at:.4f}", *(sample[column] for column in columns)])
    return timeline.getvalue()


@dataclass(frozen=True)
class FrameTick:
    """A frame the game drew: when, and the replay frame it showed."""

    unix_seconds: float
    frame: int


def read_frame_log(log: str | None, token: str, stopped_at: float) -> tuple[FrameTick, ...]:
    """The plugin's frames log of the attempt released with `token`, which must go on past `stopped_at`, the unix time
    OBS was asked to stop recording. Raises CaptureProblem if it is missing, from another attempt, malformed or cut
    off."""
    if log is None:
        raise CaptureProblem("The AutoHighlights plugin wrote no frames log.")
    rows = list(csv.reader(io.StringIO(log)))
    if not rows or rows[0] != [FRAMES_LOG_ATTEMPT, token]:
        raise CaptureProblem(f"The frames log belongs to another attempt: it starts with {rows[0] if rows else 'nothing'}.")
    if len(rows) < 2 or rows[1] != FRAMES_LOG_HEADER:
        raise CaptureProblem(f"The frames log's header is {rows[1] if len(rows) > 1 else 'missing'}, "
                             f"not {FRAMES_LOG_HEADER}.")
    ticks = []
    for line, row in enumerate(rows[2:], start=3):
        tick = parse_tick(row)
        if tick is None:
            raise CaptureProblem(f"Frames log line {line} is not a sample: {row}.")
        if ticks and tick.unix_seconds < ticks[-1].unix_seconds:
            raise CaptureProblem(f"The clock went back at frames log line {line}.")
        ticks.append(tick)
    if not ticks:
        raise CaptureProblem("The frames log has no samples.")
    if ticks[-1].unix_seconds < stopped_at:
        raise CaptureProblem(f"The frames log ends {stopped_at - ticks[-1].unix_seconds:.2f} s before the recording "
                             "did.")
    return tuple(ticks)


def parse_tick(row: Sequence[str]) -> FrameTick | None:
    if len(row) != len(FRAMES_LOG_HEADER):
        return None
    try:
        tick = FrameTick(float(row[0]), int(row[1]))
    except ValueError:
        return None
    return tick if math.isfinite(tick.unix_seconds) and tick.frame >= 0 else None


class FrameTimeStatus(StrEnum):
    OK = "ok"
    # Not in the video: shown before the recording started or after it stopped, or never shown.
    OUTSIDE_SPAN = "outside_span"
    # In the video, but when exactly can't be told.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FrameTime:
    """When a replay frame shows in the video. `seconds_to_end` is counted back from the end of the video, and only set
    when the status is OK. `reason` says why it isn't."""

    status: FrameTimeStatus
    seconds_to_end: float | None = None
    reason: str | None = None


def frame_time(ticks: Sequence[FrameTick], frame: int, stopped_at: float) -> FrameTime:
    """When the replay first showed `frame`, counted back from `stopped_at`, the unix time OBS was asked to stop
    recording, where the video ends. That is the same clock as the boost and POV logs.

    Only the first time counts: the replay may show it again after a jump back. The match clock and `frame / fps` are
    never used, because the replay's playback doesn't keep to them."""
    first = next((index for index, tick in enumerate(ticks) if tick.frame >= frame), None)
    if first is None:
        return FrameTime(FrameTimeStatus.OUTSIDE_SPAN,
                         reason=f"The replay got to frame {max(tick.frame for tick in ticks)}, never to {frame}.")
    tick = ticks[first]
    if first == 0:
        if tick.frame > frame:
            return FrameTime(FrameTimeStatus.OUTSIDE_SPAN,
                             reason=f"The replay was already at frame {tick.frame} when the log started.")
        return FrameTime(FrameTimeStatus.UNAVAILABLE,
                         reason=f"The replay already showed frame {frame} when the log started.")

    before = ticks[first - 1]
    if tick.frame == frame:
        shown_at = tick.unix_seconds
    else:
        gap, step = tick.unix_seconds - before.unix_seconds, tick.frame - before.frame
        if gap > MAX_CROSSING_GAP_SECONDS or step > MAX_FRAME_STEP:
            return FrameTime(FrameTimeStatus.UNAVAILABLE,
                             reason=f"The replay went from frame {before.frame} to {tick.frame} in {gap * 1000:.0f} ms, "
                                    f"over frame {frame}.")
        shown_at = before.unix_seconds + gap * (frame - before.frame) / step

    seconds_to_end = shown_at - stopped_at
    if seconds_to_end > 0:
        return FrameTime(FrameTimeStatus.OUTSIDE_SPAN,
                         reason=f"Frame {frame} showed {seconds_to_end:.2f} s after the recording stopped.")
    return FrameTime(FrameTimeStatus.OK, round(seconds_to_end, 4))


@dataclass(frozen=True)
class TimingDiagnostics:
    """How the replay played while it was recorded, from the frames log. Seconds are wall time."""

    ticks: int
    first_frame: int
    # The last replay frame shown before the recording stopped.
    last_recorded_frame: int
    largest_tick_gap_seconds: float
    # Game frames that showed a replay frame more than one ahead of the previous one.
    frame_skips: int
    # Game frames that showed an earlier replay frame than the previous one.
    backward_jumps: int
    # The longest the replay showed one frame while recording, as when it paused.
    longest_still_seconds: float
    log_started_before_stop_seconds: float
    log_ended_after_stop_seconds: float


def timing_diagnostics(ticks: Sequence[FrameTick], stopped_at: float) -> TimingDiagnostics:
    """The diagnostics of a frames log `read_frame_log` accepted."""
    recorded = [tick for tick in ticks if tick.unix_seconds <= stopped_at] or [ticks[0]]
    pairs = list(zip(recorded, recorded[1:]))
    longest_still, still_since = 0.0, recorded[0]
    for tick in recorded[1:]:
        if tick.frame != still_since.frame:
            still_since = tick
        longest_still = max(longest_still, tick.unix_seconds - still_since.unix_seconds)
    return TimingDiagnostics(
        ticks=len(ticks),
        first_frame=ticks[0].frame,
        last_recorded_frame=recorded[-1].frame,
        largest_tick_gap_seconds=round(max((b.unix_seconds - a.unix_seconds for a, b in pairs), default=0.0), 4),
        frame_skips=sum(1 for a, b in pairs if b.frame - a.frame > 1),
        backward_jumps=sum(1 for a, b in pairs if b.frame < a.frame),
        longest_still_seconds=round(longest_still, 4),
        log_started_before_stop_seconds=round(stopped_at - ticks[0].unix_seconds, 4),
        log_ended_after_stop_seconds=round(ticks[-1].unix_seconds - stopped_at, 4),
    )
