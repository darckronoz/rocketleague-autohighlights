import pytest

from framing import BAND_HEIGHT, CROP_HEIGHT, CROP_LEFT, MAX_CROP_TOP, MIN_CROP_TOP, Extent, crop_top

CENTRE_ACROSS = (0.45, 0.55)


def box(top: float, bottom: float, across: tuple[float, float] = CENTRE_ACROSS) -> Extent:
    return Extent(across[0], top, across[1], bottom)


def test_puts_the_top_in_the_middle_of_the_places_that_fit():
    lowest = 0.85 - CROP_HEIGHT
    highest = 0.4 - BAND_HEIGHT * CROP_HEIGHT

    assert crop_top([box(0.4, 0.5), box(0.7, 0.85)]) == pytest.approx((lowest + highest) / 2)


def test_stays_below_the_scoreboard():
    highest = 0.3 - BAND_HEIGHT * CROP_HEIGHT

    assert crop_top([box(0.3, 0.35)]) == pytest.approx((MIN_CROP_TOP + highest) / 2)


def test_stays_inside_the_frame():
    assert crop_top([box(0.95, 1)]) == pytest.approx(MAX_CROP_TOP)


def test_nothing_fits_when_the_boxes_are_too_far_apart_up_and_down():
    assert crop_top([box(0.15, 0.2), box(0.9, 0.95)]) is None


def test_nothing_fits_under_the_band_at_the_top_of_the_frame():
    assert crop_top([box(0.1, 0.2)]) is None


@pytest.mark.parametrize("across", [(CROP_LEFT - 0.01, 0.3), (0.7, 1 - CROP_LEFT + 0.01)])
def test_nothing_fits_beyond_the_sides(across):
    assert crop_top([box(0.5, 0.6, across)]) is None
