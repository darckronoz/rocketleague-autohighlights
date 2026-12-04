"""The boost HUD over the gameplay: the boost timeline the renderer saved, and the HUD's frames built from it."""

import csv
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from autohighlights_common.matches import MatchPlayer

from media import EditFailed, HudStream, VideoInfo
from overlays import BOOST_VALUES, HudSprites, display_order

# The renderer saves the timeline next to the render as <ballchasing_id><BOOST_SUFFIX>.
BOOST_SUFFIX = ".boost.csv"
RENDER_AGAIN = "Set the match back to 'downloaded' to render it again."


@dataclass(frozen=True)
class BoostTimeline:
    """Every player's boost over the video. values[i], one boost per player in replay_players order, holds from
    seconds[i] on."""

    seconds: tuple[float, ...]
    values: tuple[tuple[int, ...], ...]


def read_boost_timeline(path: Path, players: Sequence[MatchPlayer]) -> BoostTimeline:
    """The timeline the renderer saved at `path`, checked against the match's players."""
    try:
        with path.open(newline="", encoding="utf-8") as file:
            rows = list(csv.reader(file))
    except FileNotFoundError:
        raise EditFailed(f"{path.name} not found: the match was rendered before the renderer saved boost, which the HUD "
                         f"needs. {RENDER_AGAIN}") from None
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
            seconds.append(float(sample[0]))
        except (ValueError, IndexError):
            boosts = ()
        if len(boosts) != len(players) or not allowed.issuperset(boosts):
            raise EditFailed(f"{path.name} line {line} is not a boost sample: {sample}. {RENDER_AGAIN}")
        values.append(boosts)
    return BoostTimeline(tuple(seconds), tuple(values))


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
