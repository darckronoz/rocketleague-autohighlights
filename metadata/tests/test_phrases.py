import pytest

from autohighlights_common.settings import MAX_TITLE_LENGTH

from errors import MetadataFailed
from phrases import choose_title, clean_name

PHRASES = ("{name} dominando SSL", "Así juega un PRO: {name}", "{name} en otro nivel")
TAG = " | Rocket League"


def first(options):
    return options[0]


def title(name: str, used=(), phrases=PHRASES, tag=TAG, choose=first) -> str:
    return choose_title(name, used, phrases, tag, choose)


def test_puts_the_name_in_the_phrase_and_adds_the_tag_when_it_fits():
    assert title("SirRex") == "SirRex dominando SSL | Rocket League"


def test_leaves_the_tag_out_when_it_does_not_fit():
    name = "N" * (MAX_TITLE_LENGTH - len(" dominando SSL"))

    assert title(name) == f"{name} dominando SSL"


def test_takes_the_name_as_it_is_even_with_braces():
    assert title("{x}Rex}") == "{x}Rex} dominando SSL | Rocket League"


def test_a_title_without_a_tag_when_the_tag_is_empty():
    assert title("SirRex", tag="") == "SirRex dominando SSL"


def test_skips_the_phrases_the_player_already_had_with_or_without_the_tag():
    used = ["SirRex dominando SSL | Rocket League", "Así juega un PRO: SirRex"]

    assert title("SirRex", used) == "SirRex en otro nivel | Rocket League"


def test_another_player_s_titles_do_not_count():
    assert title("SirRex", ["Ice dominando SSL | Rocket League"]) == "SirRex dominando SSL | Rocket League"


def test_uses_every_phrase_again_once_all_were_used():
    used = [phrase.replace("{name}", "SirRex") for phrase in PHRASES]
    offered = []

    title("SirRex", used, choose=lambda options: offered.append(options) or options[0])

    assert len(offered[0]) == len(PHRASES)


def test_leaves_out_the_phrases_the_name_does_not_fit():
    name = "N" * (MAX_TITLE_LENGTH - len(" en otro nivel"))

    assert title(name, choose=lambda options: options[-1]) == f"{name} en otro nivel"


def test_fails_when_the_name_fits_no_title():
    with pytest.raises(MetadataFailed, match="too long"):
        title("N" * MAX_TITLE_LENGTH)


@pytest.mark.parametrize(("name", "cleaned"), [
    ("SirRex", "SirRex"),
    ("<SirRex>", "SirRex"),
    ("  Sir   Rex ", "Sir Rex"),
    ("ズン 👑", "ズン 👑"),
])
def test_cleans_the_name_for_youtube(name, cleaned):
    assert clean_name(name) == cleaned


def test_fails_when_nothing_is_left_of_the_name():
    with pytest.raises(MetadataFailed):
        clean_name(" <> ")
