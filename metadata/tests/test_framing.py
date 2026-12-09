import pytest

from framing import BAND_HEIGHT, MIN_CROP_TOP, Crop, Extent, crop_top

CROP = Crop(1.5)

CENTRE_ACROSS = (0.45, 0.55)


def box(top: float, bottom: float, across: tuple[float, float] = CENTRE_ACROSS) -> Extent:
    return Extent(across[0], top, across[1], bottom)


def test_puts_the_top_in_the_middle_of_the_places_that_fit():
    lowest = 0.85 - CROP.size
    highest = 0.4 - BAND_HEIGHT * CROP.size

    assert crop_top([box(0.4, 0.5), box(0.7, 0.85)], CROP) == pytest.approx((lowest + highest) / 2)


def test_stays_below_the_scoreboard():
    highest = 0.3 - BAND_HEIGHT * CROP.size

    assert crop_top([box(0.3, 0.35)], CROP) == pytest.approx((MIN_CROP_TOP + highest) / 2)


def test_stays_inside_the_frame():
    assert crop_top([box(0.95, 1)], CROP) == pytest.approx(CROP.max_top)


def test_nothing_fits_when_the_boxes_are_too_far_apart_up_and_down():
    assert crop_top([box(0.15, 0.2), box(0.9, 0.95)], CROP) is None


def test_nothing_fits_under_the_band_at_the_top_of_the_frame():
    assert crop_top([box(0.1, 0.2)], CROP) is None


@pytest.mark.parametrize("across", [(CROP.left - 0.01, 0.3), (0.7, 1 - CROP.left + 0.01)])
def test_nothing_fits_beyond_the_sides(across):
    assert crop_top([box(0.5, 0.6, across)], CROP) is None


def test_the_crop_is_the_frame_zoomed_and_centred_across():
    crop = Crop(2)

    assert (crop.size, crop.left, crop.max_top) == (0.5, 0.25, 0.5)


def test_a_bigger_zoom_leaves_out_what_a_smaller_one_shows():
    boxes = [box(0.5, 0.6, (0.2, 0.3))]

    assert crop_top(boxes, Crop(1.5)) is not None
    assert crop_top(boxes, Crop(2)) is None
