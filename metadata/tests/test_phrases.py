import pytest

from errors import MetadataFailed
from phrases import DESCRIPTION, MAX_TITLE_LENGTH, TITLE_PHRASES, TITLE_TAG, choose_title, clean_name

# The longest names: Steam allows 32 characters. Names up to 22 get the tag.
LONGEST_NAME = "N" * 32
LONGEST_TAGGED_NAME = "N" * 22


def first(options):
    return options[0]


def test_every_phrase_has_the_name_once():
    assert all(phrase.count("{name}") == 1 for phrase in TITLE_PHRASES)


def test_every_phrase_fits_with_the_longest_name():
    assert all(len(phrase.format(name=LONGEST_NAME)) <= MAX_TITLE_LENGTH for phrase in TITLE_PHRASES)


def test_every_phrase_takes_the_tag_with_a_22_character_name():
    assert all(len(phrase.format(name=LONGEST_TAGGED_NAME) + TITLE_TAG) <= MAX_TITLE_LENGTH for phrase in TITLE_PHRASES)


def test_titles_and_description_pass_the_db_checks():
    texts = [*TITLE_PHRASES, TITLE_TAG, DESCRIPTION]
    assert not any("<" in text or ">" in text for text in texts)
    assert DESCRIPTION.strip() and len(DESCRIPTION.encode()) <= 5000


def test_the_description_asks_for_a_like_and_a_subscription():
    assert "Rocket League de alto nivel" in DESCRIPTION
    assert "like" in DESCRIPTION and "suscríbete" in DESCRIPTION


def test_adds_the_tag_to_a_title_that_fits():
    assert choose_title("SirRex", [], first) == "SirRex dominando SSL, no tiene comparación" + TITLE_TAG


def test_leaves_the_tag_out_when_it_does_not_fit():
    name = "N" * 30

    assert choose_title(name, [], first) == TITLE_PHRASES[0].format(name=name)


def test_skips_the_phrases_the_player_already_had_with_or_without_the_tag():
    used = [TITLE_PHRASES[0].format(name="SirRex") + TITLE_TAG, TITLE_PHRASES[1].format(name="SirRex")]

    assert choose_title("SirRex", used, first) == TITLE_PHRASES[2].format(name="SirRex") + TITLE_TAG


def test_another_player_s_titles_do_not_count():
    used = [TITLE_PHRASES[0].format(name="Ice") + TITLE_TAG]

    assert choose_title("SirRex", used, first) == TITLE_PHRASES[0].format(name="SirRex") + TITLE_TAG


def test_uses_every_phrase_again_once_all_were_used():
    used = [phrase.format(name="SirRex") for phrase in TITLE_PHRASES]
    offered = []

    choose_title("SirRex", used, lambda options: offered.append(options) or options[0])

    assert len(offered[0]) == len(TITLE_PHRASES)


def test_fails_when_the_name_fits_no_title():
    with pytest.raises(MetadataFailed, match="too long"):
        choose_title("N" * MAX_TITLE_LENGTH, [], first)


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
