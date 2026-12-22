from fractions import Fraction
from pathlib import Path
from uuid import UUID

import pytest

import create_metadata
from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import Match, MatchPlayer, Player
from autohighlights_common.media import MediaError, VideoInfo
from autohighlights_common.settings import MetadataJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

from create_metadata import create, find_shot, pov_name, probe_renders
from errors import MetadataFailed
from moment import Moment

SETTINGS = example_settings(MetadataJobSettings)
METADATA = SETTINGS.metadata
INFO = VideoInfo(300, Fraction(60), 2560, 1440)
MOMENT = Moment(12, aerial=True, crop_top=0.1)


def video(*match_ids: int, players: tuple[MatchPlayer, ...] = ()) -> Video:
    return Video(7, Player("tom", "steam", "1"),
                 tuple(Match(each, 7, UUID(int=each), "https://example/replay", None, players) for each in match_ids))


def shot_of(of: Video, renders_dir: Path):
    return find_shot(of, probe_renders(of, renders_dir), METADATA)


@pytest.fixture
def renders(tmp_path, monkeypatch) -> dict[int, Exception | None]:
    """What is wrong with each match's render, by match ID: nothing, if None."""
    wrong: dict[int, Exception | None] = {1: None, 2: None}
    for match_id in wrong:
        (tmp_path / f"{UUID(int=match_id)}.mp4").touch()

    def check(path: Path, kind: type[Exception]) -> None:
        error = wrong[UUID(path.name.split(".")[0]).int]
        if isinstance(error, kind):
            raise error

    def probe(path: Path) -> VideoInfo:
        check(path, MediaError)
        return INFO

    monkeypatch.setattr(create_metadata, "probe", probe)
    monkeypatch.setattr(create_metadata, "read_pov_timeline", lambda path, seconds: check(path, MetadataFailed))
    monkeypatch.setattr(create_metadata, "pick_moment", lambda *args: MOMENT)
    return wrong


def test_the_thumbnail_comes_from_the_first_match(renders, tmp_path):
    shot = shot_of(video(2, 1), tmp_path)

    assert (shot.match.id, shot.render, shot.info, shot.moment) == (2, tmp_path / f"{UUID(int=2)}.mp4", INFO, MOMENT)


def test_the_thumbnail_comes_from_the_next_match_when_the_first_one_has_no_moment(renders, tmp_path):
    renders[2] = MetadataFailed("never hits the ball")

    assert shot_of(video(2, 1), tmp_path).match.id == 1


def test_a_video_without_any_moment_fails_with_what_is_wrong_in_each_match(renders, tmp_path):
    renders |= {1: MetadataFailed("It never hits the ball."), 2: MetadataFailed("It has no timeline.")}

    with pytest.raises(MetadataFailed, match="It has no timeline.*It never hits the ball"):
        shot_of(video(2, 1), tmp_path)


def test_every_render_is_probed_once_in_the_order_its_match_plays(renders, tmp_path):
    assert probe_renders(video(2, 1), tmp_path) == [(tmp_path / f"{UUID(int=2)}.mp4", INFO),
                                                    (tmp_path / f"{UUID(int=1)}.mp4", INFO)]


def test_a_render_that_can_t_be_read_fails_the_video(renders, tmp_path):
    renders[1] = MediaError("It is broken.", returncode=1)

    with pytest.raises(MediaError, match="It is broken."):
        probe_renders(video(2, 1), tmp_path)


def test_a_missing_render_stops_the_run_without_failing_the_video(renders, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        probe_renders(video(3), tmp_path)

    assert exit_info.value.code == JobExit.SETUP
    assert "set match 3 back to 'downloaded' and video 7 back to 'assembling'" in capsys.readouterr().err


def test_the_name_is_the_one_the_scraper_s_list_gives_the_player():
    players = (MatchPlayer("Rival", "orange"), MatchPlayer("Mohammed", "blue", pov=True))

    assert pov_name(video(1, players=players), {("steam", "1"): "<Dark>  (?)"}) == "Dark (?)"


def test_else_the_one_the_game_shows_else_the_one_of_the_video():
    players = (MatchPlayer("Rival", "orange"), MatchPlayer("<tom>  x", "blue", pov=True))

    assert pov_name(video(1, players=players), {}) == "tom x"
    assert pov_name(video(1, players=players[:1]), {}) == "tom"


def test_the_text_is_told_that_each_match_starts_when_the_ones_before_it_end(renders, tmp_path, monkeypatch):
    told = []

    def write_text(video, name, starts, *args):
        told.append((name, starts))
        raise MetadataFailed("stop here")

    monkeypatch.setattr(create_metadata, "write_text", write_text)
    players = (MatchPlayer("Mohammed", "blue", pov=True),)

    with pytest.raises(MetadataFailed, match="stop here"):
        create(video(2, 1, players=players), tmp_path, None, (), tmp_path, tmp_path, SETTINGS, None)

    assert told == [("Mohammed", [0, INFO.seconds])]
