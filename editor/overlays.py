"""Draw the overlay pages in overlays/ frame by frame with headless Chromium, as transparent PNGs.

A page lays itself out in DESIGN_WIDTH CSS pixels, and is scaled to the video's size. Once its fonts are loaded and
its text fits, it sets `data-ready` on <html>; `data-seconds` there says how long it lasts. All its motion is CSS
animations that start when the page loads and keep their end state (`animation-fill-mode: both`), so stopping
every animation at the time of a frame shows the page exactly as it is at that moment.
"""

import base64
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Self
from urllib.parse import urlencode

from playwright.sync_api import Browser, Playwright, sync_playwright

from autohighlights_common.matches import MatchPlayer

from media import FRAME_NAME, Overlay, VideoInfo

PAGES_DIR = Path(__file__).resolve().parent / "overlays"
DESIGN_WIDTH = 1920
TEAMS = ("blue", "orange")
SEEK_ANIMATIONS = "ms => { for (const animation of document.getAnimations()) { animation.pause(); animation.currentTime = ms; } }"


def intro_query(players: Sequence[MatchPlayer]) -> list[tuple[str, str]]:
    """The intro page's query: the blue names, then the orange names, in the game's order, then the POV's name."""
    query = [(team, player.name) for team in TEAMS for player in players if player.team == team]
    return query + [("pov", player.name) for player in players if player.pov]


class OverlayRenderer:
    """A headless Chromium that draws the overlay pages. Use it as a context manager."""

    def __init__(self) -> None:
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

    def render(self, page_name: str, query: Sequence[tuple[str, str]], video: VideoInfo, folder: Path) -> Overlay:
        """Draw overlays/<page_name>.html with `query`, one PNG per frame of `video`, into `folder`."""
        scale = video.width / DESIGN_WIDTH
        height = round(video.height / scale)
        page = self._browser.new_page(viewport={"width": DESIGN_WIDTH, "height": height}, device_scale_factor=scale)
        try:
            page.goto(f"{(PAGES_DIR / f'{page_name}.html').as_uri()}?{urlencode(query)}")
            page.wait_for_function("document.documentElement.dataset.ready")
            seconds = float(page.evaluate("document.documentElement.dataset.seconds"))
            frames = round(seconds * video.fps)
            folder.mkdir(parents=True, exist_ok=True)
            # Chromium's own capture with its fast PNG encoding: a few times quicker than page.screenshot at 1440p.
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})
            capture = {"format": "png", "optimizeForSpeed": True,
                       "clip": {"x": 0, "y": 0, "width": DESIGN_WIDTH, "height": height, "scale": scale}}
            for index in range(frames):
                page.evaluate(SEEK_ANIMATIONS, float(index * 1000 / video.fps))
                png = base64.b64decode(cdp.send("Page.captureScreenshot", capture)["data"])
                (folder / (FRAME_NAME % index)).write_bytes(png)
        finally:
            page.close()
        return Overlay(folder, float(frames / video.fps))
