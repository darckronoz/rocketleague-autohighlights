"""Which part of the rendered frame the thumbnail shows, and where thumbnail.html draws over it.

Positions are fractions of the frame's width and height, from its top-left corner.
"""

from collections.abc import Sequence
from dataclasses import dataclass

# The thumbnail is the rendered frame zoomed 1.5 times. Of a 2560x1440 render that is 1707x960 pixels: more than the
# thumbnail's, so it is never upscaled.
CROP_WIDTH = 2 / 3
CROP_HEIGHT = 2 / 3
# Centred across, which leaves out Rocket League's boost meter on the right 15% of the frame.
CROP_LEFT = (1 - CROP_WIDTH) / 2
# It starts below the scoreboard, which takes the top 8% of the frame, and goes no lower than the frame's bottom.
MIN_CROP_TOP = 0.085
MAX_CROP_TOP = 1 - CROP_HEIGHT
THUMBNAIL_WIDTH = 1280
THUMBNAIL_HEIGHT = 720
# The top of the thumbnail, where thumbnail.html draws the SSL badge and the name: its #band ends 270 of 1080 px down.
BAND_HEIGHT = 0.25


@dataclass(frozen=True)
class Extent:
    """A box of the frame."""

    left: float
    top: float
    right: float
    bottom: float


def crop_top(extents: Sequence[Extent]) -> float | None:
    """Where the thumbnail's top is in the frame for every one of `extents` to show whole in it, below its band. In
    the middle of the places that would do, so there is as much room above them as below. None if there is none."""
    if min(extent.left for extent in extents) < CROP_LEFT or max(extent.right for extent in extents) > CROP_LEFT + CROP_WIDTH:
        return None
    lowest = max(MIN_CROP_TOP, max(extent.bottom for extent in extents) - CROP_HEIGHT)
    highest = min(MAX_CROP_TOP, min(extent.top for extent in extents) - BAND_HEIGHT * CROP_HEIGHT)
    return (lowest + highest) / 2 if lowest <= highest else None
