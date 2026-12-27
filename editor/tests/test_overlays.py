"""The overlay pages drawn with headless Chromium. Needs Playwright's Chromium (`playwright install chromium`) and
ffmpeg on the PATH."""

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import Page

from autohighlights_common.matches import MatchPlayer
from autohighlights_common.media import VideoInfo
from autohighlights_common.settings import EditorJobSettings, OverlayTexts
from autohighlights_common.testing import example_settings

from media import FRAME_NAME
from overlays import (
    BOOST_VALUES,
    DEMOLISHED,
    DESIGN_WIDTH,
    SEEK_ANIMATIONS,
    SET_EVERY_ROW,
    OverlayRenderer,
    display_order,
    goal_card_query,
    intro_query,
    page_query,
    text_query,
)

# Small and at 30 fps, to keep the tests quick. The pages scale to any 16:9 size.
VIDEO = VideoInfo(seconds=60, fps=Fraction(30), width=320, height=180)
# The renders' size, where a CSS pixel is 4/3 of a video pixel.
RENDER = VideoInfo(seconds=60, fps=Fraction(60), width=2560, height=1440)
KICKOFF_BOOST = 33
GOLD = (255, 225, 77)
INTRO_SECONDS = 4.5
OUTRO_SECONDS = 5
CARD_SECONDS = 3
TRANSITION_SECONDS = 1.5
PLAYERS = (
    MatchPlayer("Atow", "orange", pov=True),
    MatchPlayer("TempoH", "blue"),
    MatchPlayer("Joyo", "blue"),
    MatchPlayer("Arsenal✟", "orange"),
)
SETTINGS = example_settings(EditorJobSettings)
LANGUAGE = SETTINGS.channel.language
TEXTS = SETTINGS.editor.texts
ENGLISH = OverlayTexts(
    match_number="MATCH {number} OF {total}", blue_team="BLUE", orange_team="ORANGE", ranked_header="{size}S RANKED",
    private_header="{size}S PRIVATE", pov_header="WATCHING {name}", pov_tag="YOU",
    versus="VERSUS", ranks=["DIAMOND", "CHAMP", "GRAND CHAMP", "LEGEND"], subscribe_title="SUBSCRIBE",
    promise="TO REACH {rank} TOO", subscribe_button="JOIN", subscribed_button="JOINED", demolished="GONE!",
    top_place="NO. {place}", replay_tag="AGAIN",
)
LONG = ENGLISH.model_copy(update={
    "match_number": "THIS IS THE AMAZING MATCH NUMBER {number} OF THE {total} INCREDIBLE MATCHES OF TODAY'S VIDEO",
    "blue_team": "THE BLUE TEAM OF TODAY, TOMORROW AND ALWAYS",
    "orange_team": "THE ORANGE TEAM OF TODAY, TOMORROW AND ALWAYS",
    "versus": "AGAINST",
    "ranks": ["DIAMOND III", "CHAMPION III", "GRAND CHAMPION III", "SUPERSONIC LEGEND"],
    "subscribe_title": "SUBSCRIBE TO THE CHANNEL RIGHT NOW", "promise": "AND YOU TOO WILL REACH {rank} IN NO TIME",
    "subscribe_button": "SUBSCRIBE TO THE CHANNEL", "subscribed_button": "SUBSCRIBED TO THE CHANNEL",
    "top_place": "THE GOAL IN PLACE NUMBER {place}", "replay_tag": "ONE MORE TIME FROM ANOTHER CAMERA",
})
INTRO = intro_query(PLAYERS, 2, 3, TEXTS.ranked_header)
# The room the intro keeps between its texts and the sides of the screen.
EDGE_GAP = 70
TEXTS_OF = "selector => [...document.querySelectorAll(selector)].map(element => element.textContent)"
# Each element's width as laid out, before any animation's transform, its content's and its own inner width, and its font
# size in px.
STYLE_OF = """selector => [...document.querySelectorAll(selector)].map(element =>
  [element.offsetWidth, element.scrollWidth, element.clientWidth, parseFloat(getComputedStyle(element).fontSize)])"""


def alpha(frame: Path) -> bytes:
    """The frame's alpha channel, one byte per pixel."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(frame), "-vf", "alphaextract", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        check=True, capture_output=True,
    ).stdout


def size(frame: Path) -> tuple[int, int]:
    output = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(frame)],
        check=True, capture_output=True, text=True,
    ).stdout
    width, height = output.strip().split(",")
    return int(width), int(height)


@pytest.fixture(scope="module")
def renderer():
    with OverlayRenderer(LANGUAGE, TEXTS) as renderer:
        yield renderer


@contextmanager
def page_with(texts: OverlayTexts, name: str, query: list[tuple[str, str]]) -> Iterator[Page]:
    """overlays/<name>.html with `query`, drawn in English with `texts`."""
    with (OverlayRenderer("en", texts) as renderer,
          renderer._open(name, query, VIDEO.width, VIDEO.height) as page):
        yield page.page


@pytest.fixture(scope="module")
def intro(renderer, tmp_path_factory):
    return renderer.render("intro", INTRO, VIDEO, tmp_path_factory.mktemp("intro"))


@pytest.fixture(scope="module")
def card(renderer, tmp_path_factory):
    return renderer.render("goal_card", goal_card_query(20, "Zen", "orange"), VIDEO, tmp_path_factory.mktemp("card"))


@pytest.fixture(scope="module")
def transition(renderer, tmp_path_factory):
    return renderer.render("replay_transition", [], VIDEO, tmp_path_factory.mktemp("transition"))


@pytest.fixture(scope="module")
def outro(renderer, tmp_path_factory):
    return renderer.render("outro", [], VIDEO, tmp_path_factory.mktemp("outro"))


@pytest.fixture(scope="module")
def hud(renderer):
    return renderer.render_hud(page_query(PLAYERS), RENDER)


def frames(overlay) -> list[Path]:
    return sorted(overlay.folder.glob("*.png"))


def test_page_query_lists_blue_then_orange_in_game_order_then_the_pov():
    assert page_query(PLAYERS) == [
        ("blue", "TempoH"), ("blue", "Joyo"), ("orange", "Atow"), ("orange", "Arsenal✟"), ("pov", "2"),
    ]


def test_display_order_is_blue_then_orange_in_game_order():
    assert display_order(PLAYERS) == [1, 2, 0, 3]


def test_page_query_without_a_pov():
    assert page_query([MatchPlayer("TempoH", "blue")]) == [("blue", "TempoH")]


def test_intro_query_says_which_match_of_how_many_it_is_and_the_header_of_its_playlist():
    assert INTRO == [*page_query(PLAYERS), ("number", "2"), ("total", "3"), ("header", "RANKED {size}V{size}")]


def test_text_query_gives_the_language_then_each_text_under_its_name_and_one_value_per_rank():
    query = text_query("en", ENGLISH)

    assert query[0] == ("lang", "en")
    assert {name for name, _ in query[1:]} == set(OverlayTexts.model_fields)
    assert [value for name, value in query if name == "ranks"] == ENGLISH.ranks
    assert ("promise", "TO REACH {rank} TOO") in query


@pytest.mark.parametrize("header, shown", [(ENGLISH.ranked_header, "2S RANKED"),
                                           (ENGLISH.private_header, "2S PRIVATE")])
def test_intro_shows_the_texts_and_language_given_with_the_header_of_its_playlist(header, shown):
    with page_with(ENGLISH, "intro", intro_query(PLAYERS, 2, 3, header)) as page:
        assert page.evaluate("document.documentElement.lang") == "en"
        assert page.evaluate(TEXTS_OF, ".tag") == ["BLUE", "ORANGE"]
        assert page.evaluate(TEXTS_OF, ".pov") == ["YOU"]
        assert page.evaluate(TEXTS_OF, ".plate span") == ["VERSUS"]
        assert page.evaluate(TEXTS_OF, "#number span") == ["MATCH 2 OF 3"]
        assert page.evaluate(TEXTS_OF, "#about span") == [f"{shown} / WATCHING ATOW"]


def test_only_the_pov_is_marked_when_another_player_has_their_name():
    players = (MatchPlayer("Dark", "blue"), MatchPlayer("Zen", "orange"), MatchPlayer("Dark", "orange", pov=True))
    marked = "selector => [...document.querySelectorAll(selector)].map(row => row.querySelector('.pov') !== null)"

    with page_with(ENGLISH, "intro", intro_query(players, 1, 2, ENGLISH.ranked_header)) as page:
        assert page.evaluate(marked, ".name") == [False, False, True]
        assert page.evaluate(TEXTS_OF, "#about span") == ["2S RANKED / WATCHING DARK"]
    with page_with(ENGLISH, "hud", page_query(players)) as page:
        assert page.evaluate("[...document.querySelectorAll('.row')].map(row => row.classList.contains('pov'))") == [
            False, False, True]


def test_without_a_pov_no_player_is_marked():
    players = (MatchPlayer("Dark", "blue"), MatchPlayer("Zen", "orange"))

    with page_with(ENGLISH, "intro", intro_query(players, 1, 2, ENGLISH.ranked_header)) as page:
        assert page.evaluate(TEXTS_OF, ".pov") == []
        assert page.evaluate(TEXTS_OF, "#about span") == ["1S RANKED"]
    with page_with(ENGLISH, "hud", page_query(players)) as page:
        assert page.evaluate(TEXTS_OF, ".row.pov") == []


def test_outro_shows_the_texts_given_with_the_top_rank_in_the_promise():
    with page_with(ENGLISH, "outro", []) as page:
        assert page.evaluate(TEXTS_OF, ".tier") == ENGLISH.ranks
        assert page.evaluate(TEXTS_OF, ".shout") == ["SUBSCRIBE"]
        assert page.evaluate(TEXTS_OF, ".promise") == ["TO REACH LEGEND TOO"]
        assert page.evaluate(TEXTS_OF, ".promise b") == ["LEGEND"]
        assert page.evaluate(TEXTS_OF, ".face .label") == ["JOIN", "JOINED"]


def test_hud_shows_the_demolished_text_shrunk_to_fit_and_numbers_at_their_size():
    with page_with(ENGLISH, "hud", page_query(PLAYERS)) as page:
        page.evaluate(SET_EVERY_ROW, DEMOLISHED)
        assert page.evaluate(TEXTS_OF, ".value") == ["GONE!"] * len(PLAYERS)
        for _, scroll_width, client_width, font_size in page.evaluate(STYLE_OF, ".value"):
            assert scroll_width <= client_width and font_size < 16

        page.evaluate(SET_EVERY_ROW, 50)
        assert [font_size for *_, font_size in page.evaluate(STYLE_OF, ".value")] == [24] * len(PLAYERS)


def test_intro_shrinks_long_tags_versus_and_match_number_to_fit():
    with page_with(LONG, "intro", INTRO) as page:
        page.evaluate(SEEK_ANIMATIONS, 2000)
        [(width, _, _, font_size)] = page.evaluate(STYLE_OF, "#number span")
        assert width <= 1500 and font_size < 46
        assert all(font_size < 30 for *_, font_size in page.evaluate(STYLE_OF, ".tag > span"))
        blue, orange = page.evaluate("[...document.querySelectorAll('.tag')].map(tag => tag.getBoundingClientRect())")
        assert blue["left"] >= EDGE_GAP and orange["right"] <= DESIGN_WIDTH - EDGE_GAP
        [(width, _, _, font_size)] = page.evaluate(STYLE_OF, ".plate span")
        assert width <= page.evaluate("document.querySelector('.plate').clientWidth") and font_size < 150


def test_outro_shrinks_long_ranks_title_promise_and_buttons_to_fit():
    with page_with(LONG, "outro", []) as page:
        ranks = page.evaluate(STYLE_OF, ".tier")
        assert all(width <= 300 for width, *_ in ranks[:3]) and ranks[3][0] <= 230
        assert all(width <= 1760 for width, *_ in page.evaluate(STYLE_OF, ".shout > span, .promise > span"))
        for face in page.evaluate(STYLE_OF, ".face"):
            assert face[0] == 500
        for width, *_ in page.evaluate(STYLE_OF, ".face .label"):
            assert width < 500 - 42 - 22


def test_the_goal_card_shows_the_place_and_the_scorer_in_their_team_s_colours():
    with page_with(ENGLISH, "goal_card", goal_card_query(20, "Zen", "orange")) as page:
        assert page.evaluate(TEXTS_OF, "#place span, #name b") == ["NO. 20", "Zen"]
        assert page.evaluate("document.body.className") == "orange"


def test_the_goal_card_shrinks_long_texts_to_stay_clear_of_the_boost_meter():
    with page_with(LONG, "goal_card", goal_card_query(20, "W" * 32, "blue")) as page:
        [(slab, *_)] = page.evaluate(STYLE_OF, "#slab")
        [(place, _, _, size)] = page.evaluate(STYLE_OF, "#place span")

    assert slab <= 1480 and place <= 420 and size < 130


def test_the_transition_shrinks_a_long_text_to_fit():
    with page_with(LONG, "replay_transition", []) as page:
        assert page.evaluate(TEXTS_OF, "#tag b") == [LONG.replay_tag]
        [(width, _, _, size)] = page.evaluate(STYLE_OF, "#tag b")

    assert width <= 1300 and size < 260


@pytest.mark.parametrize("name, seconds", [("intro", INTRO_SECONDS), ("outro", OUTRO_SECONDS), ("card", CARD_SECONDS),
                                           ("transition", TRANSITION_SECONDS)])
def test_draws_one_frame_per_video_frame_at_the_video_size(request, name, seconds):
    overlay = request.getfixturevalue(name)

    assert overlay.seconds == seconds
    assert len(frames(overlay)) == seconds * VIDEO.fps
    assert frames(overlay)[0].name == FRAME_NAME % 0
    assert size(frames(overlay)[-1]) == (VIDEO.width, VIDEO.height)


def test_intro_leaves_the_kickoff_clear_before_and_after_it(intro):
    assert max(alpha(frames(intro)[0])) == 0
    assert max(alpha(frames(intro)[-1])) == 0


def test_intro_shows_the_names_in_the_middle(intro):
    assert max(alpha(frames(intro)[int(2 * VIDEO.fps)])) == 255


def test_outro_dims_the_whole_held_frame(outro):
    assert min(alpha(frames(outro)[-1])) > 128


def test_hud_sits_beside_the_scoreboard_on_even_pixels(hud):
    box = hud.box

    assert 0 < box.y < 40 and box.y + box.height < RENDER.height / 4
    assert box.x + box.width / 2 == pytest.approx(RENDER.width / 2, abs=2)
    assert all(value % 2 == 0 for value in (box.x, box.y, box.width, box.height))
    assert hud.base.size == (box.width, box.height)


def test_hud_has_one_row_per_player_blue_on_the_left(hud):
    middle = hud.box.width / 2

    assert len(hud.row_boxes) == len(PLAYERS)
    assert all(row.x + row.width < middle for row in hud.row_boxes[:2])
    assert all(row.x > middle for row in hud.row_boxes[2:])
    for first, second in zip(hud.row_boxes, hud.row_boxes[1:]):
        assert first.y + first.height <= second.y or first.x + first.width <= second.x


def test_hud_draws_every_row_at_every_value(hud):
    assert tuple(hud.rows) == BOOST_VALUES
    for images in hud.rows.values():
        assert [image.size for image in images] == [(row.width, row.height) for row in hud.row_boxes]


def test_hud_rows_change_with_the_value(hud):
    for row in range(len(PLAYERS)):
        pictures = [hud.rows[value][row].tobytes() for value in (DEMOLISHED, 0, 50, 100)]
        assert len(set(pictures)) == len(pictures)


def test_hud_rows_fit_the_plates_they_were_cut_from(hud):
    """A row pasted at its box over the base gives the page as Chromium drew it."""
    for row, box in enumerate(hud.row_boxes):
        cut = hud.base.crop((box.x, box.y, box.x + box.width, box.y + box.height))
        assert cut.tobytes() == hud.rows[KICKOFF_BOOST][row].tobytes()


def test_hud_draws_only_the_povs_row_in_gold(hud):
    pov_row = display_order(PLAYERS).index(next(index for index, player in enumerate(PLAYERS) if player.pov))

    gold_rows = [row for row, image in enumerate(hud.rows[KICKOFF_BOOST]) if GOLD + (255,) in image.get_flattened_data()]

    assert gold_rows == [pov_row]


# A small short, to keep the tests quick: the page scales to any 9:16 size.
SHORT_WIDTH, SHORT_HEIGHT = 720, 1280
# Where a 16:9 gameplay starts, centred down a 9:16 short.
GAMEPLAY_TOP = (SHORT_HEIGHT - SHORT_WIDTH * 9 / 16) / 2


def label_box(renderer: OverlayRenderer, folder: Path, text: str, top: int, side: int) -> tuple[int, int, int, int]:
    """The box of the label's solid pixels, ignoring the faint glow around them, as left, top, right and bottom."""
    dest = renderer.render_image("short_label", [("text", text), ("top", str(top)), ("side", str(side))],
                                 SHORT_WIDTH, SHORT_HEIGHT, folder / "label.png")
    with Image.open(dest) as image:
        assert image.size == (SHORT_WIDTH, SHORT_HEIGHT)
        assert image.mode == "RGBA"
        return image.getchannel("A").point(lambda value: 255 if value > 128 else 0).getbbox()


def test_the_short_label_is_one_picture_with_the_text_in_its_safe_margins(renderer, tmp_path):
    left, top, right, bottom = label_box(renderer, tmp_path, "SirRex", 12, 8)

    assert top >= 0.12 * SHORT_HEIGHT
    assert bottom < GAMEPLAY_TOP
    assert abs((left + right) / 2 - SHORT_WIDTH / 2) < 0.02 * SHORT_WIDTH


def test_a_long_label_shrinks_to_keep_clear_of_the_sides(renderer, tmp_path):
    left, _, right, _ = label_box(renderer, tmp_path, "AVeryLongPlayerNameThatGoesOnAndOn", 12, 8)

    assert left >= 0.08 * SHORT_WIDTH
    assert right <= 0.92 * SHORT_WIDTH


def test_the_short_label_ends_above_the_gameplay_at_its_lowest(renderer, tmp_path):
    _, _, _, bottom = label_box(renderer, tmp_path, "Ж名SirRex", 25, 0)

    assert bottom < GAMEPLAY_TOP


def box_of(frame: Path) -> tuple[int, int, int, int]:
    """The box that holds everything the frame shows: left, top, right and bottom."""
    with Image.open(frame) as image:
        return image.getchannel("A").getbbox()


def test_the_goal_card_only_covers_the_lower_part_and_ends_small_in_the_left_corner(card):
    pictures = [alpha(frame) for frame in frames(card)]
    upper = VIDEO.width * VIDEO.height * 65 // 100

    assert max(pictures[0]) == 0 and max(pictures[int(1.5 * VIDEO.fps)]) == 255
    assert all(max(picture[:upper]) == 0 for picture in pictures)
    left, top, right, bottom = box_of(frames(card)[-1])
    assert left == 0 and right < VIDEO.width / 3 and top > VIDEO.height * 0.85 and bottom < VIDEO.height


def test_the_transition_covers_the_whole_picture_where_the_video_cuts(transition):
    cut = round(transition.cut_seconds * VIDEO.fps)

    assert max(alpha(frames(transition)[0])) == 0
    assert all(min(alpha(frame)) == 255 for frame in frames(transition)[cut - 1:cut + 1])


def test_the_transition_leaves_only_its_tag_in_the_upper_right_corner(transition):
    left, top, right, bottom = box_of(frames(transition)[-1])

    assert left > VIDEO.width * 0.75 and top > 0 and right < VIDEO.width and bottom < VIDEO.height * 0.15


def test_every_frame_of_an_animation_has_the_same_format_even_without_a_see_through_pixel(transition):
    modes = set()
    for frame in frames(transition):
        with Image.open(frame) as image:
            modes.add(image.mode)

    assert modes == {"RGBA"}
