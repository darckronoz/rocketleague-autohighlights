import pytest

from autohighlights_common.matches import MatchPlayer, ProPlayer

from errors import ReplayRejected
from players import ReplayPlayer, choose_pro, find_player, match_players, rank_pros

STEAM_PRO = ProPlayer("☆ esk. ☆", "steam", "76561198314070409", "orange")
EPIC_PRO = ProPlayer("Joseph Mourinho", "epic", "062501267958489AAFA8AE3671732975", "blue")

STEAM_PLAYER = ReplayPlayer("Steam|76561198314070409|0", "☆ esk. ☆", "orange", "steam", "76561198314070409", "")
EPIC_PLAYER = ReplayPlayer(
    "Epic|062501267958489aafa8ae3671732975|0", "Joseph Mourinho", "blue", "epic", "0",
    "062501267958489aafa8ae3671732975",
)
OTHER_PLAYER = ReplayPlayer("Steam|76561198110871358|0", "Rocket", "orange", "steam", "76561198110871358", "")
PLAYERS = [OTHER_PLAYER, STEAM_PLAYER, EPIC_PLAYER]


def test_rank_pros_prefers_mvp_then_winning_team_then_order():
    first = ProPlayer("first", team="blue")
    winner = ProPlayer("winner", team="orange", on_winning_team=True)
    mvp = ProPlayer("mvp", team="orange", mvp=True, on_winning_team=True)
    last = ProPlayer("last", team="blue")

    assert rank_pros([first, winner, last, mvp]) == [mvp, winner, first, last]


def test_find_player_matches_steam_id():
    assert find_player(STEAM_PRO, PLAYERS) == STEAM_PLAYER


def test_find_player_matches_epic_account_id_ignoring_case():
    assert find_player(EPIC_PRO, PLAYERS) == EPIC_PLAYER


def test_find_player_does_not_match_id_of_another_platform():
    pro = ProPlayer("Rocket", "epic", "76561198110871358", "blue")

    assert find_player(pro, PLAYERS) is None


def test_find_player_falls_back_to_unique_name_on_same_team():
    pro = ProPlayer("Rocket", "steam", "76561190000000000", "orange")

    assert find_player(pro, PLAYERS) == OTHER_PLAYER


def test_find_player_ignores_name_on_other_team():
    pro = ProPlayer("Rocket", "steam", "76561190000000000", "blue")

    assert find_player(pro, PLAYERS) is None


def test_find_player_ignores_ambiguous_name():
    twin = ReplayPlayer("Epic|abc|0", "Rocket", "orange", "epic", "0", "abc")
    pro = ProPlayer("Rocket", "steam", "76561190000000000", "orange")

    assert find_player(pro, [*PLAYERS, twin]) is None


def test_choose_pro_skips_ranked_pros_missing_from_replay():
    absent_mvp = ProPlayer("gone", "steam", "1", "blue", mvp=True, on_winning_team=True)

    assert choose_pro([absent_mvp, STEAM_PRO], PLAYERS) == (STEAM_PRO, STEAM_PLAYER)


def test_choose_pro_follows_ranking():
    mvp = ProPlayer(EPIC_PRO.name, EPIC_PRO.platform, EPIC_PRO.platform_id, "blue", mvp=True, on_winning_team=True)

    assert choose_pro([STEAM_PRO, mvp], PLAYERS) == (mvp, EPIC_PLAYER)


def test_choose_pro_rejects_replay_without_any_pro():
    with pytest.raises(ReplayRejected, match="None of the pro players"):
        choose_pro([ProPlayer("gone", "steam", "1", "blue")], PLAYERS)


def test_match_players_keeps_game_order_and_marks_followed_player():
    assert match_players(PLAYERS, STEAM_PLAYER) == (
        MatchPlayer("Rocket", "orange"),
        MatchPlayer("☆ esk. ☆", "orange", pov=True),
        MatchPlayer("Joseph Mourinho", "blue"),
    )
