import json

from autohighlights_common.matches import MatchStats, PlayerStats, ProPlayer

PRO = PlayerStats("steam", "1", "blue", score=734, goals=2)
STATS = MatchStats(overtime=True, players=(PRO, PlayerStats("epic", "1", "orange", saves=3)))


def test_match_stats_read_back_as_they_were_stored():
    assert MatchStats.from_dict(json.loads(json.dumps(STATS.to_dict()))) == STATS


def test_match_stats_of_a_player_go_by_platform_and_id_whatever_the_name():
    assert STATS.of(ProPlayer("Renamed", platform="steam", platform_id="1")) == PRO


def test_match_stats_of_a_player_who_is_not_in_the_replay_are_none():
    assert STATS.of(ProPlayer("Pro", platform="xbox", platform_id="1")) is None
