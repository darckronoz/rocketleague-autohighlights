"""Draw the overlay pages in overlays/ with headless Chromium, as transparent images.

A page lays itself out in DESIGN_WIDTH CSS pixels, and is scaled to the video's size. Every page gets the channel's
language and the overlay texts in its query. Once its fonts are loaded and its text fits, it sets `data-ready` on
<html>.

The intro, the outro, and the card and the transition of a top are animations, drawn frame by frame: `data-seconds` on <html> says how long they last. All
their motion is CSS animations that start when the page loads and keep their end state (`animation-fill-mode: both`),
so stopping every animation at the time of a frame shows the page exactly as it is at that moment.

The HUD is drawn in pieces instead: its plates once, and each player's row at every boost value. The short's label is
drawn as one picture.
"""

import base64
import io
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self
from urllib.parse import urlencode

from PIL import Image
from playwright.sync_api import Browser, CDPSession, Page, Playwright, sync_playwright

from autohighlights_common.matches import MatchPlayer
from autohighlights_common.media import VideoInfo
from autohighlights_common.settings import OverlayTexts

from media import FRAME_NAME, Box, Overlay

PAGES_DIR = Path(__file__).resolve().parent / "overlays"
DESIGN_WIDTH = 1920
TEAMS = ("blue", "orange")
SEEK_ANIMATIONS = "ms => { for (const animation of document.getAnimations()) { animation.pause(); animation.currentTime = ms; } }"
# A row of the HUD shows a boost from 0 to 100, or DEMOLISHED while the player has no car.
DEMOLISHED = -1
BOOST_VALUES = (DEMOLISHED, *range(101))
HUD_LAYOUT = """() => {
  const box = element => { const r = element.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
  return { plates: [...document.querySelectorAll(".plate")].map(box).filter(([, , width]) => width > 0),
           rows: [...document.querySelectorAll(".row")].map(box) };
}"""
SET_EVERY_ROW = "value => document.querySelectorAll('.row').forEach((row, index) => setBoost(index, value))"


@dataclass(frozen=True)
class HudSprites:
    """The HUD in video pixels: where it goes, and a picture of it with every row at the kickoff boost. Then, for each
    of BOOST_VALUES, each row's picture at that value: rows[value][row]. Rows are in display order, and their boxes
    are relative to the HUD's box."""

    box: Box
    base: Image.Image
    row_boxes: tuple[Box, ...]
    rows: dict[int, tuple[Image.Image, ...]]


def display_order(players: Sequence[MatchPlayer]) -> list[int]:
    """The players' indexes in the order the pages show them: blue, then orange, each in the game's order."""
    return [index for team in TEAMS for index, player in enumerate(players) if player.team == team]


def page_query(players: Sequence[MatchPlayer]) -> list[tuple[str, str]]:
    """A page's query: each player's name under their team, in display order, then the POV's position in that order, as
    two players can have the same name."""
    ordered = [players[index] for index in display_order(players)]
    return [(player.team, player.name) for player in ordered] + [
        ("pov", str(position)) for position, player in enumerate(ordered) if player.pov
    ]


def intro_query(players: Sequence[MatchPlayer], number: int, total: int, header: str) -> list[tuple[str, str]]:
    """The intro's query: the players, which of the video's `total` matches it is, and the header of its playlist."""
    return [*page_query(players), ("number", str(number)), ("total", str(total)), ("header", header)]


def goal_card_query(place: int, scorer: str, team: str) -> list[tuple[str, str]]:
    """The query of the card on a goal of a top: its place, and its scorer's name and team."""
    return [("place", str(place)), ("name", scorer), ("team", team)]


def text_query(language: str, texts: OverlayTexts) -> list[tuple[str, str]]:
    """The query that gives a page the channel's `language` as lang, and each of `texts` under its name. A list of
    texts gives one value per item."""
    query = [("lang", language)]
    for name, value in texts.model_dump().items():
        query += [(name, item) for item in value] if isinstance(value, list) else [(name, value)]
    return query


def video_box(rect: Sequence[float], scale: float, even: bool = False) -> Box:
    """The CSS pixel rectangle [x, y, width, height] in video pixels, rounded outwards, to even ones if `even`."""
    step = 2 if even else 1
    x, y, width, height = (value * scale for value in rect)
    left, top = (math.floor(value / step) * step for value in (x, y))
    right, bottom = (math.ceil(value / step) * step for value in (x + width, y + height))
    return Box(left, top, right - left, bottom - top)


def with_alpha(png: bytes) -> bytes:
    """The picture as a PNG with transparency. Chromium leaves it out of a picture without any see-through pixel, and
    ffmpeg starts its filters over when the format changes from one frame of an animation to the next."""
    image = Image.open(io.BytesIO(png))
    if image.mode == "RGBA":
        return png
    converted = io.BytesIO()
    image.convert("RGBA").save(converted, "PNG", compress_level=1)
    return converted.getvalue()


@dataclass(frozen=True)
class OpenPage:
    page: Page
    cdp: CDPSession
    scale: float
    height: int

    def capture(self, box: Box) -> bytes:
        """A PNG of `box`, in video pixels."""
        clip = {"x": box.x / self.scale, "y": box.y / self.scale, "width": box.width / self.scale,
                "height": box.height / self.scale, "scale": self.scale}
        # Chromium's own capture with its fast PNG encoding: a few times quicker than page.screenshot at 1440p.
        result = self.cdp.send("Page.captureScreenshot", {"format": "png", "optimizeForSpeed": True, "clip": clip})
        return base64.b64decode(result["data"])


class OverlayRenderer:
    """A headless Chromium that draws the overlay pages in the channel's `language`, with `texts`. Use it as a context
    manager."""

    def __init__(self, language: str, texts: OverlayTexts) -> None:
        self._texts = text_query(language, texts)
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    def __enter__(self) -> Self:
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch()
        except BaseException:
            self._playwright.stop()
            raise
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        try:
            self._browser.close()
        finally:
            self._playwright.stop()

    @contextmanager
    def _open(self, page_name: str, query: Sequence[tuple[str, str]], width: int, height: int) -> Iterator[OpenPage]:
        """overlays/<page_name>.html with `query`, laid out and scaled for a video `width` x `height`, with a
        transparent background."""
        scale = width / DESIGN_WIDTH
        height = round(height / scale)
        page = self._browser.new_page(viewport={"width": DESIGN_WIDTH, "height": height}, device_scale_factor=scale)
        try:
            page.goto(f"{(PAGES_DIR / f'{page_name}.html').as_uri()}?{urlencode([*query, *self._texts])}")
            page.wait_for_function("document.documentElement.dataset.ready")
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})
            yield OpenPage(page, cdp, scale, height)
        finally:
            page.close()

    def render(self, page_name: str, query: Sequence[tuple[str, str]], video: VideoInfo, folder: Path) -> Overlay:
        """Draw the animation overlays/<page_name>.html with `query`, one PNG per frame of `video`, into `folder`."""
        with self._open(page_name, query, video.width, video.height) as page:
            seconds = float(page.page.evaluate("document.documentElement.dataset.seconds"))
            frames = round(seconds * video.fps)
            folder.mkdir(parents=True, exist_ok=True)
            whole = Box(0, 0, video.width, video.height)
            for index in range(frames):
                page.page.evaluate(SEEK_ANIMATIONS, float(index * 1000 / video.fps))
                (folder / (FRAME_NAME % index)).write_bytes(with_alpha(page.capture(whole)))
            cut = page.page.evaluate("document.documentElement.dataset.cutSeconds")
        return Overlay(folder, float(frames / video.fps), None if cut is None else float(cut))

    def render_image(self, page_name: str, query: Sequence[tuple[str, str]], width: int, height: int,
                     dest: Path) -> Path:
        """Draw the still overlays/<page_name>.html with `query`, at `width` x `height`, as the PNG `dest`."""
        with self._open(page_name, query, width, height) as page:
            dest.write_bytes(page.capture(Box(0, 0, width, height)))
        return dest

    def render_hud(self, query: Sequence[tuple[str, str]], video: VideoInfo) -> HudSprites:
        """Draw overlays/hud.html with `query` in pieces, for `video`.

        The rows never overlap, so every row is set to the same value and they are all cut from one capture.
        """
        with self._open("hud", query, video.width, video.height) as page:
            layout = page.page.evaluate(HUD_LAYOUT)
            plates = layout["plates"]
            left, top = min(x for x, _, _, _ in plates), min(y for _, y, _, _ in plates)
            right, bottom = max(x + w for x, _, w, _ in plates), max(y + h for _, y, _, h in plates)
            # Even, so the box keeps its place and size when ffmpeg halves its colour resolution.
            box = video_box([left, top, right - left, bottom - top], page.scale, even=True)
            row_boxes = tuple(
                Box(row.x - box.x, row.y - box.y, row.width, row.height)
                for row in (video_box(rect, page.scale) for rect in layout["rows"])
            )

            def capture() -> Image.Image:
                return Image.open(io.BytesIO(page.capture(box))).convert("RGBA")

            base = capture()
            rows: dict[int, tuple[Image.Image, ...]] = {}
            for value in BOOST_VALUES:
                page.page.evaluate(SET_EVERY_ROW, value)
                image = capture()
                rows[value] = tuple(image.crop((row.x, row.y, row.x + row.width, row.y + row.height)) for row in row_boxes)
        return HudSprites(box, base, row_boxes, rows)
