import pytest

from autohighlights_common.highlights import ReplayPlayer
from autohighlights_common.matches import MatchPlayer, PlayerStats, ProPlayer

from errors import ReplayRejected
from players import find_player, match_players, require_player

STEAM_PRO = ProPlayer("☆ esk. ☆", "steam", "76561198314070409", "orange")
EPIC_PRO = ProPlayer("Joseph Mourinho", "epic", "062501267958489AAFA8AE3671732975", "blue")

STEAM_PLAYER = ReplayPlayer("Steam|76561198314070409|0", "☆ esk. ☆", "orange", "steam", "76561198314070409", "")
EPIC_PLAYER = ReplayPlayer(
    "Epic|062501267958489aafa8ae3671732975|0", "Joseph Mourinho", "blue", "epic", "0",
    "062501267958489aafa8ae3671732975",
)
OTHER_PLAYER = ReplayPlayer("Steam|76561198110871358|0", "Rocket", "orange", "steam", "76561198110871358", "")
PLAYERS = [OTHER_PLAYER, STEAM_PLAYER, EPIC_PLAYER]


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


def test_require_player_finds_the_video_s_player_whoever_was_the_mvp():
    assert require_player(STEAM_PRO, PLAYERS) == STEAM_PLAYER


@pytest.mark.parametrize("pro, named", [
    (ProPlayer("gone", "steam", "1", "blue"), r"gone \(steam, blue\)"),
    (None, "unknown"),
])
def test_require_player_rejects_a_replay_the_player_is_not_in(pro, named):
    with pytest.raises(ReplayRejected, match=f"The video's player, {named}, is not in the replay. Replay players: Rocket"):
        require_player(pro, PLAYERS)


def test_match_players_keeps_game_order_and_marks_followed_player():
    assert match_players(PLAYERS, STEAM_PLAYER, ()) == (
        MatchPlayer("Rocket", "orange"),
        MatchPlayer("☆ esk. ☆", "orange", pov=True),
        MatchPlayer("Joseph Mourinho", "blue"),
    )


def test_match_players_get_the_account_of_their_stats_as_ballchasing_names_it():
    stats = (PlayerStats("epic", EPIC_PRO.platform_id, "blue"), PlayerStats("steam", STEAM_PRO.platform_id, "orange"),
             PlayerStats(None, None, "orange"))

    assert match_players(PLAYERS, STEAM_PLAYER, stats) == (
        MatchPlayer("Rocket", "orange"),
        MatchPlayer("☆ esk. ☆", "orange", pov=True, platform="steam", platform_id="76561198314070409"),
        MatchPlayer("Joseph Mourinho", "blue", platform="epic", platform_id="062501267958489AAFA8AE3671732975"),
    )
