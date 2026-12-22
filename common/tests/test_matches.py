import json

from autohighlights_common.matches import MatchPlayer, MatchStats, PlayerStats, ProPlayer, pov_player_name

PRO = PlayerStats("steam", "1", "blue", score=734, goals=2)
STATS = MatchStats(overtime=True, players=(PRO, PlayerStats("epic", "1", "orange", saves=3)))


def test_match_stats_read_back_as_they_were_stored():
    assert MatchStats.from_dict(json.loads(json.dumps(STATS.to_dict()))) == STATS


def test_match_stats_of_a_player_go_by_platform_and_id_whatever_the_name():
    assert STATS.of(ProPlayer("Renamed", platform="steam", platform_id="1")) == PRO


def test_match_stats_of_a_player_who_is_not_in_the_replay_are_none():
    assert STATS.of(ProPlayer("Pro", platform="xbox", platform_id="1")) is None


def test_the_pov_name_is_the_one_the_game_shows_for_the_recorded_player():
    assert pov_player_name([MatchPlayer("Rival", "orange"), MatchPlayer(" tom ", "blue", pov=True)]) == " tom "
    assert pov_player_name([MatchPlayer("Rival", "orange")]) is None
