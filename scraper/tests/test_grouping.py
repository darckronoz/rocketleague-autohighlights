from dataclasses import replace
from itertools import islice

from autohighlights_common.settings import ScraperJobSettings
from autohighlights_common.testing import example_settings

from builders import POTATO, TOM, ids, saved
from grouping import VideoRules, choose_replays, iter_videos

RULES = VideoRules.from_settings(example_settings(ScraperJobSettings).scraper)


def videos(*replays) -> list[tuple[str, list[int]]]:
    return [(video.player.name, ids(video.replays)) for video in iter_videos(replays, RULES)]


def test_the_rules_leave_room_for_the_end_card_in_the_longest_video():
    assert RULES == VideoRules(min_seconds=600, max_seconds=885, min_matches=2, max_matches=4)


def test_the_newest_replays_that_last_long_enough_make_a_video():
    assert ids(choose_replays([saved(1, 6), saved(2, 5), saved(3, 7)], RULES)) == [1, 2]


def test_a_newer_choice_wins_over_one_with_fewer_replays():
    assert ids(choose_replays([saved(1, 4), saved(2, 4), saved(3, 3), saved(4, 7)], RULES)) == [1, 2, 3]


def test_the_choice_with_the_fewest_replays_wins_when_both_reach_as_far_back():
    assert ids(choose_replays([saved(1, 3), saved(2, 3), saved(3, 8)], RULES)) == [1, 3]


def test_a_replay_that_makes_the_video_too_long_is_left_out():
    assert ids(choose_replays([saved(1, 9), saved(2, 8), saved(3, 5)], RULES)) == [1, 3]


def test_no_video_from_too_little_or_too_many_short_replays():
    assert choose_replays([saved(1, 6)], RULES) is None
    assert choose_replays([saved(1, 12)], RULES) is None
    assert choose_replays([saved(1, 4), saved(2, 4)], RULES) is None
    assert choose_replays([saved(each, 2.4) for each in range(1, 9)], RULES) is None


def test_the_limits_themselves_make_a_video():
    assert choose_replays([saved(1, 5), saved(2, 5)], RULES)
    assert choose_replays([saved(1, 7.375), saved(2, 7.375)], RULES)
    assert choose_replays([saved(1, 7.375), saved(2, 7.4)], RULES) is None


def test_what_is_added_to_the_matches_kept_follows_the_rules_with_them():
    kept = [saved(1, 5), saved(2, 3)]

    assert ids(choose_replays([saved(3, 9), saved(4, 4)], RULES, kept)) == [4]
    assert choose_replays([saved(3, 9)], RULES, kept) is None
    assert choose_replays([saved(3, 2)], RULES, [*kept, saved(4, 2), saved(5, 2)]) is None


def test_each_player_gets_a_video_before_any_gets_another():
    replays = [*(saved(each, 6) for each in range(1, 5)), saved(5, 6, POTATO), saved(6, 6, POTATO)]

    assert videos(*replays) == [("tom", [1, 2]), ("Potato", [5, 6]), ("tom", [3, 4])]


def test_the_player_with_the_newest_replay_goes_first_under_the_name_they_had_in_it():
    renamed = replace(TOM, name="tom 2")

    assert videos(saved(1, 6, POTATO), saved(2, 6, renamed), saved(3, 6, TOM), saved(4, 6, POTATO)) == [
        ("Potato", [1, 4]), ("tom 2", [2, 3])]


def test_a_replay_with_two_pros_goes_in_one_video_only():
    assert videos(saved(1, 6, TOM, POTATO), saved(2, 6, TOM), saved(3, 6, POTATO)) == [("tom", [1, 2])]


def test_videos_are_only_worked_out_as_they_are_asked_for():
    replays = [saved(each, 6) for each in range(1, 100)]

    assert [ids(video.replays) for video in islice(iter_videos(replays, RULES), 2)] == [[1, 2], [3, 4]]


def test_no_replays_make_no_videos():
    assert videos() == []
