import json
from dataclasses import replace

from autohighlights_common.matches import (
    MatchPlayer,
    MatchStats,
    Player,
    PlayerStats,
    ProPlayer,
    pov_player,
    pov_player_name,
    pov_shown_name,
    shown_name,
    shown_players,
)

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


def test_a_match_player_without_an_account_reads_back_as_one_rendered_before_accounts_were_stored():
    assert MatchPlayer.from_dict({"name": "tom", "team": "blue", "pov": True}).account == (None, None)
    assert MatchPlayer("tom", "blue", platform="steam", platform_id="1").account == ("steam", "1")


def test_the_pov_player_is_the_recorded_one():
    pov = MatchPlayer("tom", "blue", pov=True)
    assert pov_player([MatchPlayer("Rival", "orange"), pov]) == pov
    assert pov_player([MatchPlayer("Rival", "orange")]) is None


def test_the_shown_name_is_the_listed_one_when_the_account_is_listed_and_the_game_s_otherwise():
    listed = {("steam", "1"): "Dark"}
    assert shown_name(("steam", "1"), "Mohammed", listed) == "Dark"
    assert shown_name(("steam", "2"), "Mohammed", listed) == "Mohammed"
    assert shown_name((None, None), "Mohammed", listed) == "Mohammed"


def test_the_pov_s_shown_name_is_the_listed_one_else_the_game_s_else_the_one_the_player_has():
    dark = Player("Dark", "steam", "1")
    players = [MatchPlayer("Rival", "orange"), MatchPlayer("Mohammed", "blue", pov=True)]

    assert pov_shown_name(dark, players, {("steam", "1"): "Dark(?)"}) == "Dark(?)"
    assert pov_shown_name(dark, players, {}) == "Mohammed"
    assert pov_shown_name(dark, players[:1], {}) == "Dark"


def test_the_shown_players_are_the_same_ones_with_the_listed_names_of_those_listed():
    rival = MatchPlayer("ZenRL", "orange", platform="steam", platform_id="2")
    stranger = MatchPlayer("Rival", "orange", platform="epic", platform_id="2")
    # Rendered before accounts were stored: the video's player still says who the POV is.
    pov = MatchPlayer("Mohammed", "blue", pov=True)
    teammate = MatchPlayer("AtowRL", "blue", platform="steam", platform_id="3")
    listed = {("steam", "1"): "Dark", ("steam", "2"): "Zen", ("steam", "3"): "Atow"}

    assert shown_players(Player("Dark(?)", "steam", "1"), [rival, stranger, pov, teammate], listed) == (
        replace(rival, name="Zen"), stranger, replace(pov, name="Dark"), replace(teammate, name="Atow"),
    )
