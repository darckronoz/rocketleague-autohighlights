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

from create_metadata import find_shot, pov_name
from errors import MetadataFailed
from moment import Moment

METADATA = example_settings(MetadataJobSettings).metadata
INFO = VideoInfo(300, Fraction(60), 2560, 1440)
MOMENT = Moment(12, aerial=True, crop_top=0.1)


def video(*match_ids: int) -> Video:
    return Video(7, Player("tom", "steam", "1"),
                 tuple(Match(each, 7, UUID(int=each), "https://example/replay", None) for each in match_ids))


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
    shot = find_shot(video(2, 1), tmp_path, METADATA)

    assert (shot.match.id, shot.render, shot.moment) == (2, tmp_path / f"{UUID(int=2)}.mp4", MOMENT)


@pytest.mark.parametrize("error", [MetadataFailed("never hits the ball"), MediaError("broken", returncode=1)])
def test_the_thumbnail_comes_from_the_next_match_when_the_first_one_has_no_moment(renders, tmp_path, error):
    renders[2] = error

    assert find_shot(video(2, 1), tmp_path, METADATA).match.id == 1


def test_a_video_without_any_moment_fails_with_what_is_wrong_in_each_match(renders, tmp_path):
    renders |= {1: MetadataFailed("It never hits the ball."), 2: MediaError("It is broken.", returncode=1)}

    with pytest.raises(MetadataFailed, match="It is broken.*It never hits the ball"):
        find_shot(video(2, 1), tmp_path, METADATA)


def test_a_missing_render_stops_the_run_without_failing_the_video(renders, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        find_shot(video(3), tmp_path, METADATA)

    assert exit_info.value.code == JobExit.SETUP
    assert "set match 3 back to 'downloaded' and video 7 back to 'assembling'" in capsys.readouterr().err


def test_the_name_is_the_one_the_game_shows_for_the_player():
    assert pov_name([MatchPlayer("Rival", "orange"), MatchPlayer("<tom>  x", "blue", pov=True)]) == "tom x"
    with pytest.raises(MetadataFailed, match="POV player"):
        pov_name([MatchPlayer("Rival", "orange")])
