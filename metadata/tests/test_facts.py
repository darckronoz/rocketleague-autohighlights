from uuid import uuid4

from autohighlights_common.matches import Match, MatchStats, PlayerStats, ProPlayer
from autohighlights_common.settings import StandoutStats
from autohighlights_common.videos import Video

from facts import Fact, video_facts

STANDOUT = StandoutStats(goals=5, saves=5, flip_resets=10)
DARK = ProPlayer("Mohammed", "steam", "1", "blue", on_winning_team=True)
LISTED = {("steam", "1"): "Dark", ("epic", "2"): "Zen", ("epic", "3"): "  <Vatira>  ", ("steam", "4"): "Atow"}


def video(*players: PlayerStats, overtime: bool = False, stats: bool = True) -> Video:
    first = Match(1, 7, uuid4(), "https://example/replay", DARK, (), MatchStats(overtime, players) if stats else None)
    other = Match(2, 7, uuid4(), "https://example/replay", DARK, (), MatchStats(True, (
        PlayerStats("steam", "1", "blue", goals=9),)))
    return Video(7, DARK, (first, other))


def facts(of: Video) -> list[Fact]:
    return video_facts(of, LISTED, STANDOUT, choose=lambda names: names[0])


def test_listed_players_of_the_first_match_are_a_rival_or_a_teammate_by_their_team():
    found = facts(video(PlayerStats("steam", "1", "blue"), PlayerStats("steam", "4", "blue"),
                        PlayerStats("epic", "2", "orange"), PlayerStats("epic", "3", "orange")))

    assert found == [Fact("rival", {"rival": "Zen"}), Fact("teammate", {"teammate": "Atow"}), Fact("format")]


def test_a_rival_is_chosen_at_random_among_the_listed_ones_with_their_listed_name_cleaned():
    offered = []

    def choose(names):
        offered.append(names)
        return names[-1]

    found = video_facts(video(PlayerStats("steam", "1", "blue"), PlayerStats("epic", "2", "orange"),
                              PlayerStats("epic", "3", "orange"), PlayerStats("xbox", "5", "orange")),
                        LISTED, STANDOUT, choose)

    assert offered == [["Zen", "Vatira"]]
    assert found[0] == Fact("rival", {"rival": "Vatira"})


def test_unlisted_players_are_no_fact():
    assert facts(video(PlayerStats("steam", "1", "blue"), PlayerStats("xbox", "9", "orange"))) == [Fact("format")]


def test_stats_of_the_first_match_count_from_their_standout_and_overtime_counts():
    found = facts(video(PlayerStats("steam", "1", "blue", goals=5, saves=4, flip_resets=10), overtime=True))

    assert found == [Fact("goals", {"goals": "5"}), Fact("flip_resets", {"flip_resets": "10"}), Fact("overtime"),
                     Fact("format")]


def test_facts_come_in_their_tiers():
    found = facts(video(PlayerStats("steam", "1", "blue", saves=6), PlayerStats("epic", "2", "orange")))

    assert [fact.tier for fact in found] == [1, 2, 3]


def test_without_the_player_s_stats_only_the_format_is_known():
    assert facts(video(stats=False)) == [Fact("format")]
    assert facts(video(PlayerStats("epic", "2", "orange", goals=9))) == [Fact("format")]
