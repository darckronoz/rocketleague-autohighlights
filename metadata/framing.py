"""Which part of the rendered frame the thumbnail shows, and where thumbnail.html draws over it.

Positions are fractions of the width and height, from the top-left corner.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Window:
    left: float
    top: float
    width: float
    height: float

    def relative(self, x: float, y: float) -> tuple[float, float]:
        """The point (x, y) of the frame, as a fraction of this window."""
        return (x - self.left) / self.width, (y - self.top) / self.height


# The rendered frame zoomed 1.5 times on the action, which leaves out Rocket League's scoreboard (the top 8% of the
# frame) and boost meter (bottom right). Of a 2560x1440 render that is 1707x960 pixels: more than the thumbnail's, so
# it is never upscaled.
CROP = Window(left=1 / 6, top=0.085, width=2 / 3, height=2 / 3)
THUMBNAIL_WIDTH = 1280
THUMBNAIL_HEIGHT = 720
# The top of the thumbnail, where thumbnail.html draws the SSL badge and the name: its #band ends 270 of 1080 px down.
BAND_HEIGHT = 0.25
# How far inside the thumbnail's other edges the car and the ball stay.
EDGE_MARGIN = 0.05


def in_view(x: float, y: float) -> bool:
    """Whether the point (x, y) of the rendered frame shows in the thumbnail, clear of its edges and of the band."""
    left, top = CROP.relative(x, y)
    return EDGE_MARGIN <= left <= 1 - EDGE_MARGIN and BAND_HEIGHT <= top <= 1 - EDGE_MARGIN
