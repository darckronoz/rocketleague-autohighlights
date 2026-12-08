"""The boost HUD over the gameplay: the boost timeline the renderer saved, and the HUD's frames built from it."""

import csv
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.matches import MatchPlayer
from autohighlights_common.media import VideoInfo

from media import EditFailed, HudStream
from overlays import BOOST_VALUES, DEMOLISHED, HudSprites, display_order

# The renderer saves the timeline next to the render as <ballchasing_id><BOOST_SUFFIX>.
BOOST_SUFFIX = ".boost.csv"
RENDER_AGAIN = "Set the match back to 'ready' to download and render it again."
# A demolished car is out of play for 3 s. At a kickoff, every car is out of play for a few frames, which the HUD
# does not show.
MIN_DEMOLISHED_SECONDS = 1.0


@dataclass(frozen=True)
class BoostTimeline:
    """Every player's boost over the video. values[i], one boost per player in replay_players order, holds from
    seconds[i] on."""

    seconds: tuple[float, ...]
    values: tuple[tuple[int, ...], ...]


def read_boost_timeline(path: Path, players: Sequence[MatchPlayer], video_seconds: float) -> BoostTimeline:
    """The timeline the renderer saved at `path` for a render `video_seconds` long, checked against the match's
    players. Its times are counted back from the end of the render. Moments out of play shorter than
    MIN_DEMOLISHED_SECONDS keep the boost from before them."""
    try:
        with path.open(newline="", encoding="utf-8") as file:
            rows = list(csv.reader(file))
    except FileNotFoundError:
        raise EditFailed(f"{path.name} not found: the match was rendered before the renderer saved boost, which the HUD "
                         f"needs. {RENDER_AGAIN}") from None
    except (UnicodeDecodeError, csv.Error) as error:
        raise EditFailed(f"{path.name} is not a UTF-8 CSV file: {error}. {RENDER_AGAIN}") from None
    if len(rows) < 2:
        raise EditFailed(f"{path.name} has no boost samples. {RENDER_AGAIN}")
    header, *samples = rows
    names = [player.name for player in players]
    if header[1:] != names:
        raise EditFailed(f"{path.name} has the boost of {header[1:]}, not of the match's players {names}. {RENDER_AGAIN}")

    allowed = set(BOOST_VALUES)
    seconds, values = [], []
    for line, sample in enumerate(samples, start=2):
        try:
            boosts = tuple(int(value) for value in sample[1:])
            seconds.append(video_seconds + float(sample[0]))
        except (ValueError, IndexError):
            boosts = ()
        if len(boosts) != len(players) or not allowed.issuperset(boosts):
            raise EditFailed(f"{path.name} line {line} is not a boost sample: {sample}. {RENDER_AGAIN}")
        values.append(boosts)
    return without_short_gaps(BoostTimeline(tuple(seconds), tuple(values)))


def without_short_gaps(timeline: BoostTimeline) -> BoostTimeline:
    """`timeline` with each player's moments out of play that are shorter than MIN_DEMOLISHED_SECONDS filled with their
    boost from just before, or just after at the start. Being out of play until the end, a player who left, stays."""
    columns = [list(column) for column in zip(*timeline.values)]
    for column in columns:
        start = None
        for index in range(len(column) + 1):
            out = index < len(column) and column[index] == DEMOLISHED
            if out and start is None:
                start = index
            elif not out and start is not None:
                ended = timeline.seconds[index] if index < len(column) else math.inf
                if ended - timeline.seconds[start] < MIN_DEMOLISHED_SECONDS:
                    column[start:index] = [column[start - 1] if start else column[index]] * (index - start)
                start = None
    return BoostTimeline(timeline.seconds, tuple(zip(*columns)))


def frame_boosts(timeline: BoostTimeline, fps: Fraction, frames: int) -> Iterator[tuple[int, ...]]:
    """The boosts on each of the video's first `frames` frames: those of the last sample at or before the frame.
    Frames before the first sample take its boosts."""
    sample, last = 0, len(timeline.seconds) - 1
    for frame in range(frames):
        time = float(frame / fps)
        while sample < last and timeline.seconds[sample + 1] <= time:
            sample += 1
        yield timeline.values[sample]


def hud_stream(sprites: HudSprites, timeline: BoostTimeline, players: Sequence[MatchPlayer], video: VideoInfo) -> HudStream:
    """The HUD's frames for every frame of `video`. A row is only drawn again when its value changes."""
    order = display_order(players)
    frames = round(video.seconds * video.fps)

    def draw() -> Iterator[bytes]:
        canvas = sprites.base.copy()
        shown: list[int | None] = [None] * len(order)
        for boosts in frame_boosts(timeline, video.fps, frames):
            for row, player in enumerate(order):
                value = boosts[player]
                if value != shown[row]:
                    box = sprites.row_boxes[row]
                    canvas.paste(sprites.rows[value][row], (box.x, box.y))
                    shown[row] = value
            yield canvas.tobytes()

    return HudStream(sprites.box, draw())
