"""Draw the thumbnail: the moment's frame from the render, zoomed on the action, with the badge and the POV player's
name drawn over it by the editor's thumbnail.html, in headless Chromium."""

from pathlib import Path
from urllib.parse import urlencode

from PIL import Image
from playwright.sync_api import sync_playwright

from autohighlights_common.media import MediaError, VideoInfo, run
from autohighlights_common.settings import MetadataSettings

from framing import Crop

# The page is in the editor's overlays, with the pages it shares its look with. The image keeps the repo's layout.
PAGE = Path(__file__).resolve().parent.parent / "editor" / "overlays" / "thumbnail.html"
# The overlay pages are laid out in 1920x1080 CSS pixels.
DESIGN_WIDTH = 1920
DESIGN_HEIGHT = 1080


def extract_frame(render: Path, video: VideoInfo, seconds: float, crop_top: float, settings: MetadataSettings,
                  out: Path) -> None:
    """Save the frame of `render` at `seconds` as a PNG of the thumbnail's size in `settings`: the part of it the
    thumbnail shows, whose top is `crop_top` of the way down."""
    crop = Crop(settings.zoom)
    width, height = round(crop.size * video.width), round(crop.size * video.height)
    left, top = round(crop.left * video.width), min(round(crop_top * video.height), video.height - height)
    run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{seconds:.6f}", "-i", str(render), "-frames:v", "1",
        # The renders are BT.709 (OBS's default), so their colours are read with that matrix.
        "-vf", f"crop={width}:{height}:{left}:{top},"
               f"scale={settings.thumbnail_width}:{settings.thumbnail_height}:flags=lanczos:in_color_matrix=bt709:"
               "in_range=tv",
        str(out),
    ])
    if not out.is_file():
        raise MediaError(f"ffmpeg found no frame at {seconds:.3f} s of {render.name}.")


def trimmed_badge(badge: Path) -> Image.Image:
    """The badge image without the transparent margin around it, so the page can place it by its edges. Raises
    ValueError if it is fully transparent."""
    with Image.open(badge) as image:
        image = image.convert("RGBA")
    edges = image.getchannel("A").getbbox()
    if edges is None:
        raise ValueError(f"{badge} is fully transparent.")
    return image.crop(edges)


def draw_thumbnail(frame: Path, badge: Path, name: str, language: str, width: int, out: Path) -> None:
    """Draw thumbnail.html in `language` with `frame`, `badge` and `name` as a PNG `width` pixels wide, and 16:9, at
    `out`."""
    query = urlencode({"frame": frame.resolve().as_uri(), "badge": badge.resolve().as_uri(), "name": name,
                       "lang": language})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(
                viewport={"width": DESIGN_WIDTH, "height": DESIGN_HEIGHT},
                device_scale_factor=width / DESIGN_WIDTH,
            )
            page.goto(f"{PAGE.as_uri()}?{query}")
            page.wait_for_function("document.documentElement.dataset.ready")
            page.screenshot(path=out)
        finally:
            browser.close()
