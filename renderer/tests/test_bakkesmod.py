import pytest

import bakkesmod
from bakkesmod import RocketLeague
from errors import ReplayFailed

VIEW = {"player": "", "ok": True}
PLAYING = {"last_event": "released", "in_replay": True, "frame": 100, "num_frames": 9000, "replay_seconds": 50.0,
           "speed": 1.0, "game_fps": 240.0, "view": VIEW}


class Clock:
    """Time that only passes when the code sleeps."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def game(monkeypatch):
    """A Rocket League whose plugin writes each of the statuses it is given, then keeps the last one. It keeps the
    commands it was sent."""
    monkeypatch.setattr(bakkesmod, "rcon_settings", lambda: (9002, "password"))
    monkeypatch.setattr(bakkesmod, "time", Clock())

    def start(*changes: dict) -> RocketLeague:
        statuses = [PLAYING | {"time": index} | change for index, change in enumerate(changes)]
        monkeypatch.setattr(bakkesmod, "read_status", lambda: statuses.pop(0) if len(statuses) > 1 else statuses[0])
        rocket_league = RocketLeague()
        rocket_league.sent = []
        rocket_league.send = lambda *commands: rocket_league.sent.extend(commands)
        return rocket_league

    return start


def test_seeks_a_frame_and_returns_its_time(game):
    rocket_league = game({"last_event": "seek_requested", "frame": -1},
                         {"last_event": "sought", "frame": 2001, "replay_seconds": 91.5})

    assert rocket_league.seek(2000) == 91.5
    assert rocket_league.sent == ['autohighlights_seek "2000"']


def test_seeks_a_time(game):
    rocket_league = game({"last_event": "sought", "replay_seconds": 73.1})

    assert rocket_league.seek_time(73) == 73.1
    assert rocket_league.sent == ['autohighlights_seek_time "73.000"']


def test_a_time_the_clock_skips_is_reached_from_before_it(game):
    # The replay lands past the gap and plays on, so it never gets to 167.8 or 163.8.
    rocket_league = game({"last_event": "seek_requested", "replay_seconds": 175.2})
    send = rocket_league.send

    def land_before_the_gap(*commands):
        if commands == ('autohighlights_seek_time "159.800"',):
            game({"last_event": "sought", "replay_seconds": 159.9})
        send(*commands)

    rocket_league.send = land_before_the_gap

    assert rocket_league.seek_time(167.8) == 159.9
    assert rocket_league.sent == [f'autohighlights_seek_time "{seconds}"'
                                  for seconds in ("167.800", "163.800", "159.800")]


def test_a_refused_jump_is_not_tried_from_before(game):
    rocket_league = game({"last_event": "error: not in replay"})

    with pytest.raises(ReplayFailed, match="did not jump to 73.0 s"):
        rocket_league.seek_time(73)
    assert len(rocket_league.sent) == 1


def test_a_status_from_an_earlier_jump_is_never_taken(game):
    rocket_league = game({"last_event": "sought", "frame": 500}, {"last_event": "sought", "frame": 2000,
                                                                  "replay_seconds": 91.5})

    assert rocket_league.seek(2000) == 91.5


def test_sets_the_speed_and_the_director_camera(game):
    rocket_league = game({"speed": 0.5, "speed_changes": 0})

    rocket_league.set_speed(0.5)
    rocket_league.director()

    assert rocket_league.sent == ['autohighlights_speed "0.5"', "autohighlights_director"]


def test_sets_the_speed_and_when_it_changes_at_once(game):
    rocket_league = game({"last_event": "sought", "speed_changes": 0}, {"speed_changes": 2}, {"speed_changes": 7})

    rocket_league.set_speed(1.0, [(99, 0.5), (100.5, 1.0)])

    assert rocket_league.sent == ['autohighlights_speed "1.0" "99.000" "0.5" "100.500" "1.0"']
    # It took the first status with all the changes, and none after it.
    assert bakkesmod.read_status()["speed_changes"] == 7


@pytest.mark.parametrize(("command", "message"), [
    (lambda game: game.seek(2000), "did not jump to frame 2000"),
    (lambda game: game.seek_time(73), "did not jump to 73.0 s"),
    (lambda game: game.set_speed(0.5), "Could not set the replay's speed to 0.5"),
    (lambda game: game.set_speed(1.0, [(99, 0.5)]), "Could not set the replay's speed to 1.0, with 1 changes"),
    (lambda game: game.director(), "Could not use the director camera"),
])
@pytest.mark.parametrize("status", [{"last_event": "error: not in replay"}, {"view": {"player": "x", "ok": True}}])
def test_a_command_that_is_refused_or_never_done_fails_the_replay(game, command, message, status):
    with pytest.raises(ReplayFailed, match=message):
        command(game(status))


@pytest.mark.parametrize(("end", "command"), [(None, 'autohighlights_release "abc"'),
                                              (53, 'autohighlights_release "abc" "53.000"')])
def test_releases_the_replay_until_an_end(game, end, command):
    rocket_league = game({"paused": False})

    rocket_league.release("abc", end)

    assert rocket_league.sent == [command]


def test_waits_until_the_replay_pauses_on_its_end(game):
    rocket_league = game({"frame": 101, "game_fps": 1}, {"frame": 102, "game_fps": 2},
                         {"frame": 103, "game_fps": 3, "last_event": "ended"})

    assert rocket_league.wait_for_pause(lambda: None, 60) == (1, 2, 3)


def test_waits_until_the_replay_ends(game):
    rocket_league = game({"frame": 8000}, {"frame": 8998, "replay_seconds": 400.0})

    assert len(rocket_league.wait_for_end(lambda: None, 60)) == 2


def test_a_replay_that_stops_before_its_end_is_stuck(game):
    with pytest.raises(ReplayFailed, match="stuck at frame 100 of 9000"):
        game({}).wait_for_pause(lambda: None, 60)
