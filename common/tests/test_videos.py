from uuid import uuid4

from autohighlights_common.matches import Match, MatchStats, Player, PlayerStats, ProPlayer
from autohighlights_common.videos import VideoRef, best_first


def match(match_id: int, won: bool, score: int = 0, goals: int = 0, stats: bool = True) -> Match:
    player = ProPlayer("Pro", "steam", "1", "blue", on_winning_team=won)
    rival = PlayerStats("steam", "2", "orange", score=9999, goals=99)
    return Match(match_id, 1, uuid4(), "https://example/replay", player, stats=MatchStats(
        False, (rival, PlayerStats("steam", "1", "blue", score=score, goals=goals))) if stats else None)


def order(*matches: Match) -> list[int]:
    return [each.id for each in best_first(matches)]


def test_a_won_match_goes_before_a_lost_one_with_more_points():
    assert order(match(1, won=False, score=900), match(2, won=True, score=500)) == [2, 1]


def test_then_the_player_s_points_decide_and_then_their_goals():
    assert order(match(1, True, 500, 1), match(2, True, 700, 0), match(3, True, 500, 2)) == [2, 3, 1]


def test_equal_matches_keep_their_order_and_one_without_stats_goes_last():
    assert order(match(1, True, stats=False), match(2, True, 10), match(3, True, 10)) == [2, 3, 1]


def test_a_video_is_called_by_its_id_and_player_or_their_account_when_the_name_is_blank():
    assert VideoRef(12, Player("tom", "steam", "1")).label == "12 (tom)"
    assert VideoRef(12, Player("  ", "steam", "1")).label == "12 (1)"
