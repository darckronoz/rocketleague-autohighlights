"""The thumbnail's frame cut from a short generated video, and the page drawn with Playwright's Chromium. Needs ffmpeg
and ffprobe on the PATH, and Playwright's Chromium (`playwright install chromium-headless-shell`)."""

import subprocess
from pathlib import Path

import pytest
from PIL import Image

from autohighlights_common.media import MediaError, probe

from autohighlights_common.settings import MetadataJobSettings
from autohighlights_common.testing import example_settings

from framing import MIN_CROP_TOP, Crop
from thumbnail import draw_thumbnail, extract_frame, trimmed_badge

SETTINGS = example_settings(MetadataJobSettings)
METADATA = SETTINGS.metadata
THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT = METADATA.thumbnail_width, METADATA.thumbnail_height
CROP = Crop(METADATA.zoom)
MAX_CROP_TOP = CROP.max_top

# Red for its first second, then blue. A white box in the top-left corner stands for the HUD the crop leaves out, and
# a green one at the bottom shows only when the crop goes all the way down.
SOURCE_GRAPH = (
    "color=c=red:s=640x360:r=30:d=1[a];color=c=blue:s=640x360:r=30:d=1[b];"
    "[a][b]concat=n=2:v=1:a=0,drawbox=x=0:y=0:w=100:h=30:color=white:t=fill,"
    "drawbox=x=300:y=330:w=40:h=30:color=lime:t=fill"
)


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("source") / "render.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-filter_complex", SOURCE_GRAPH,
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-colorspace", "bt709", str(path)],
        check=True,
    )
    return path


def colour_at(image: Path, x: int, y: int) -> tuple[int, int, int]:
    with Image.open(image) as picture:
        return picture.convert("RGB").getpixel((x, y))


def test_cuts_the_frame_at_the_moment_to_the_thumbnail_size(source, tmp_path):
    frame = tmp_path / "frame.png"

    extract_frame(source, probe(source), 1.5, CROP, MIN_CROP_TOP, METADATA, frame)

    with Image.open(frame) as picture:
        assert picture.size == (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT)
    red, _, blue = colour_at(frame, THUMBNAIL_WIDTH // 2, THUMBNAIL_HEIGHT // 2)
    assert blue > 200 and red < 50


def test_leaves_out_what_is_outside_the_crop(source, tmp_path):
    frame = tmp_path / "frame.png"

    extract_frame(source, probe(source), 0.5, CROP, MIN_CROP_TOP, METADATA, frame)

    red, green, _ = colour_at(frame, 0, 0)
    assert red > 200 and green < 50
    red, green, _ = colour_at(frame, THUMBNAIL_WIDTH // 2, THUMBNAIL_HEIGHT - 5)
    assert red > 200 and green < 50


def test_moves_the_crop_down_to_its_top(source, tmp_path):
    frame = tmp_path / "frame.png"

    extract_frame(source, probe(source), 0.5, CROP, MAX_CROP_TOP, METADATA, frame)

    red, green, _ = colour_at(frame, THUMBNAIL_WIDTH // 2, THUMBNAIL_HEIGHT - 5)
    assert green > 200 and red < 50


def test_reports_a_moment_past_the_end(source, tmp_path):
    with pytest.raises(MediaError):
        extract_frame(source, probe(source), 10, CROP, MIN_CROP_TOP, METADATA, tmp_path / "frame.png")


def test_trims_the_badge_to_its_edges(tmp_path):
    path = tmp_path / "badge.png"
    picture = Image.new("RGBA", (100, 100))
    picture.paste((255, 255, 255, 255), (30, 40, 50, 50))
    picture.save(path)

    assert trimmed_badge(path).size == (20, 10)


def test_rejects_a_fully_transparent_badge(tmp_path):
    path = tmp_path / "badge.png"
    Image.new("RGBA", (100, 100)).save(path)

    with pytest.raises(ValueError, match="transparent"):
        trimmed_badge(path)


def test_draws_the_thumbnail_over_the_frame(source, tmp_path):
    frame, badge, out = tmp_path / "frame.png", tmp_path / "badge.png", tmp_path / "thumbnail.png"
    extract_frame(source, probe(source), 1.5, CROP, MIN_CROP_TOP, METADATA, frame)
    Image.new("RGBA", (200, 120), (255, 255, 255, 255)).save(badge)

    draw_thumbnail(frame, badge, "SirRex", SETTINGS.channel.language, THUMBNAIL_WIDTH, out)

    with Image.open(out) as picture:
        assert picture.size == (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT)
    # The frame shows below the band, and the badge in it.
    red, _, blue = colour_at(out, THUMBNAIL_WIDTH // 2, THUMBNAIL_HEIGHT * 3 // 4)
    assert blue > 150 and red < 50
    assert min(colour_at(out, 60, 90)) > 200


def test_cuts_the_frame_to_the_size_and_zoom_of_the_settings(source, tmp_path):
    zoomed, frame = tmp_path / "zoomed.png", tmp_path / "frame.png"
    settings = METADATA.model_copy(update={"thumbnail_width": 640, "thumbnail_height": 360, "zoom": 3})

    extract_frame(source, probe(source), 0.5, Crop(3), Crop(3).max_top, settings, zoomed)
    extract_frame(source, probe(source), 0.5, CROP, MAX_CROP_TOP, METADATA, frame)

    with Image.open(zoomed) as picture:
        assert picture.size == (640, 360)
    # The green box at the bottom, centred across, fills more of the thumbnail zoomed 3 times than 1.5 times.
    red, green, _ = colour_at(zoomed, int(0.43 * 640), 355)
    assert green > 200 and red < 50
    red, green, _ = colour_at(frame, int(0.43 * THUMBNAIL_WIDTH), THUMBNAIL_HEIGHT - 5)
    assert red > 200 and green < 50


def test_draws_the_thumbnail_at_the_width_given(source, tmp_path):
    frame, badge, out = tmp_path / "frame.png", tmp_path / "badge.png", tmp_path / "thumbnail.png"
    extract_frame(source, probe(source), 1.5, CROP, MIN_CROP_TOP, METADATA, frame)
    Image.new("RGBA", (200, 120), (255, 255, 255, 255)).save(badge)

    draw_thumbnail(frame, badge, "SirRex", "en", 960, out)

    with Image.open(out) as picture:
        assert picture.size == (960, 540)
