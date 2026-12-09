"""Which part of the rendered frame the thumbnail shows, and where thumbnail.html draws over it.

Positions are fractions of the frame's width and height, from its top-left corner.
"""

from collections.abc import Sequence
from dataclasses import dataclass

# The thumbnail starts below the scoreboard, which takes the top 8% of the frame.
MIN_CROP_TOP = 0.085
# The top of the thumbnail, where thumbnail.html draws the badge and the name: its #band ends 270 of 1080 px down.
BAND_HEIGHT = 0.25


@dataclass(frozen=True)
class Crop:
    """The part of the rendered frame the thumbnail shows: the frame zoomed `zoom` times, centred across, which at a
    zoom of 1.43 or more leaves out Rocket League's boost meter on the right 15% of the frame."""

    zoom: float

    @property
    def size(self) -> float:
        """Its width and height, as a share of the frame's."""
        return 1 / self.zoom

    @property
    def left(self) -> float:
        return (1 - self.size) / 2

    @property
    def max_top(self) -> float:
        """The lowest its top goes, with its bottom at the frame's."""
        return 1 - self.size


@dataclass(frozen=True)
class Extent:
    """A box of the frame."""

    left: float
    top: float
    right: float
    bottom: float


def crop_top(extents: Sequence[Extent], crop: Crop) -> float | None:
    """Where the top of `crop` is in the frame for every one of `extents` to show whole in it, below its band. In the
    middle of the places that would do, so there is as much room above them as below. None if there is none."""
    left, right = min(extent.left for extent in extents), max(extent.right for extent in extents)
    if left < crop.left or right > crop.left + crop.size:
        return None
    lowest = max(MIN_CROP_TOP, max(extent.bottom for extent in extents) - crop.size)
    highest = min(crop.max_top, min(extent.top for extent in extents) - BAND_HEIGHT * crop.size)
    return (lowest + highest) / 2 if lowest <= highest else None
