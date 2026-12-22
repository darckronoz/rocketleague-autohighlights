from dataclasses import replace
from datetime import timedelta
from itertools import islice

from autohighlights_common.settings import ScraperJobSettings
from autohighlights_common.testing import example_settings

from builders import NOW, OTHER_MATCHUP, POTATO, PRIVATE, RANKED, TOM, ZEN, ids, listed_players, saved
from grouping import Rotation, VideoRules, choose_for, choose_replays, iter_videos

RULES = VideoRules.from_settings(example_settings(ScraperJobSettings).scraper)
PLAYERS = listed_players(TOM, POTATO)


def videos(*replays, playlist: str = RANKED, rotation: Rotation | None = None) -> list[tuple[str, list[int]]]:
    rotation = rotation or Rotation(PLAYERS, {})
    return [(video.listed.name, ids(video.replays)) for video in iter_videos(rotation, replays, RULES, playlist)]


def order(rotation: Rotation) -> list[str]:
    return [player.name for player in rotation]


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


def test_ranked_matches_of_the_player_go_together_whoever_else_played_them():
    replays = [saved(1, 6, accounts=("steam:1", "steam:5")), saved(2, 6, days_ago=40)]

    assert ids(choose_for(RANKED, replays, RULES)) == [1, 2]


def test_a_private_video_is_one_matchup_within_12_hours():
    other = saved(1, 6, playlist=PRIVATE, hours_ago=1, accounts=OTHER_MATCHUP)
    same = [saved(2, 6, playlist=PRIVATE, hours_ago=2), saved(3, 6, playlist=PRIVATE, hours_ago=14)]

    assert ids(choose_for(PRIVATE, [other, *same], RULES)) == [2, 3]
    assert choose_for(PRIVATE, [other, same[0], saved(3, 6, playlist=PRIVATE, hours_ago=14.1)], RULES) is None


def test_an_older_matchup_makes_the_video_when_the_newest_cannot():
    replays = [saved(1, 6, playlist=PRIVATE, hours_ago=1), saved(2, 6, playlist=PRIVATE, days_ago=30),
               saved(3, 6, playlist=PRIVATE, days_ago=30.2)]

    assert ids(choose_for(PRIVATE, replays, RULES)) == [2, 3]


def test_an_older_matchup_is_found_past_many_replays_of_the_newest():
    """The newest matchup's games are all too short for a video: 21 of them, more than are looked at at once."""
    newest = [saved(each, 2, playlist=PRIVATE, hours_ago=each / 10) for each in range(1, 22)]
    older = [saved(30, 6, playlist=PRIVATE, days_ago=5), saved(31, 6, playlist=PRIVATE, days_ago=5.1)]

    assert ids(choose_for(PRIVATE, [*newest, *older], RULES)) == [30, 31]


def test_a_private_replay_without_its_players_accounts_makes_no_video():
    replays = [replace(saved(1, 6, playlist=PRIVATE), player_accounts=None),
               replace(saved(2, 6, playlist=PRIVATE), player_accounts=None)]

    assert choose_for(PRIVATE, replays, RULES) is None


def test_what_is_added_to_a_private_video_keeps_its_matchup():
    kept = [saved(10, 6, playlist=PRIVATE, hours_ago=5)]
    available = [saved(1, 5, playlist=PRIVATE, hours_ago=4, accounts=OTHER_MATCHUP),
                 saved(2, 5, playlist=PRIVATE, hours_ago=6), saved(3, 5, playlist=PRIVATE, hours_ago=20)]

    assert ids(choose_for(PRIVATE, available, RULES, kept)) == [2]
    assert choose_for(PRIVATE, [available[0], available[2]], RULES, kept) is None


def test_each_player_gets_a_video_before_any_gets_another():
    replays = [*(saved(each, 6) for each in range(1, 5)), saved(5, 6, POTATO), saved(6, 6, POTATO)]

    assert videos(*replays) == [("tom", [1, 2]), ("Potato", [5, 6]), ("tom", [3, 4])]


def test_players_without_a_video_go_first_in_the_list_s_order_then_the_one_whose_latest_video_is_oldest():
    rotation = Rotation(listed_players(TOM, POTATO, ZEN), {TOM.account: NOW - timedelta(days=1),
                                                   POTATO.account: NOW - timedelta(days=3)})

    assert order(rotation) == ["Zen", "Potato", "tom"]


def test_players_whose_latest_videos_are_as_old_follow_the_list():
    rotation = Rotation(listed_players(ZEN, TOM, POTATO), {ZEN.account: NOW, TOM.account: NOW, POTATO.account: NOW})

    assert order(rotation) == ["Zen", "tom", "Potato"]


def test_a_player_who_gets_a_video_goes_to_the_back_for_the_next_playlist():
    rotation = Rotation(PLAYERS, {})
    assert videos(saved(1, 6), saved(2, 6), rotation=rotation) == [("tom", [1, 2])]

    assert order(rotation) == ["Potato", "tom"]


def test_the_video_s_player_is_as_they_were_in_its_newest_replay():
    renamed = replace(TOM, name="tom 2")

    [video] = iter_videos(Rotation(PLAYERS, {}), [saved(1, 6, renamed), saved(2, 6, TOM)], RULES, RANKED)

    assert (video.listed.name, video.player, video.playlist) == ("tom", renamed, RANKED)


def test_a_video_never_mixes_playlists():
    replays = [saved(1, 6), saved(2, 6, playlist=PRIVATE)]

    assert videos(*replays) == []
    assert videos(*replays, playlist=PRIVATE) == []


def test_only_the_players_of_the_list_get_videos():
    assert videos(saved(1, 6, ZEN), saved(2, 6, ZEN)) == []


def test_a_replay_with_two_listed_players_goes_in_one_video_only():
    assert videos(saved(1, 6, TOM, POTATO), saved(2, 6, TOM), saved(3, 6, POTATO)) == [("tom", [1, 2])]


def test_videos_are_only_worked_out_as_they_are_asked_for():
    replays = [saved(each, 6) for each in range(1, 100)]

    assert [ids(video.replays) for video in islice(iter_videos(Rotation(PLAYERS, {}), replays, RULES, RANKED), 2)] == [
        [1, 2], [3, 4]]


def test_no_replays_make_no_videos():
    assert videos() == []
