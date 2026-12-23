"""A rendered short packaged on a fake DB, from a tiny generated video. Needs ffmpeg and ffprobe."""

import dataclasses
import json
import shutil
import subprocess
import sys
from collections.abc import Collection
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import create_metadata
import shorts
from autohighlights_common import media
from autohighlights_common.highlights import (
    Short,
    ShortLayout,
    ShortMedia,
    ShortPlay,
    ShortSources,
    ShortStage,
    ShortState,
    SourcePlay,
)
from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import PRIVATE_PLAYLIST, RANKED_PLAYLIST, MatchPlayer, Player
from autohighlights_common.settings import MetadataJobSettings, fill
from autohighlights_common.testing import example_settings

from llm import LlmError
from package import FORMAT_VERSION
from short_writer import ShortDraft
from shorts import READY_DIR_NAME, package_next, shorts_to_skip
from writer import TITLES

EXAMPLE = example_settings(MetadataJobSettings)
SETTINGS = EXAMPLE.model_copy(update={"shorts": EXAMPLE.shorts.model_copy(update={"enabled": True})})
KEY = "v7-m3-abcdef12"
DRAFT = ShortDraft(titles=["{name} no tiene freno"] * TITLES,
                   caption="{name} no perdona en esta partida 🔥 ¡Síguenos para ver más!")
PLAYERS = (MatchPlayer("Rival", "orange"), MatchPlayer("Sir<Rex>", "blue", pov=True))
# Match 3 of video 7, with two goals of tom's.
SOURCES = ShortSources(UUID(int=3), RANKED_PLAYLIST, PLAYERS, (
    SourcePlay(ShortPlay(11, 2.0, 14.0, 17.0), 1, 840),
    SourcePlay(ShortPlay(12, 21.5, 33.5, 36.5), 2, 1700),
), 7, Player("tom", "steam", "76561198000000001"))


def as_jsonb(value: Any) -> Any:
    """`value` as Postgres gives a JSONB value back: its objects' keys shortest first."""
    if isinstance(value, dict):
        return {key: as_jsonb(value[key]) for key in sorted(value, key=lambda key: (len(key), key))}
    if isinstance(value, list):
        return [as_jsonb(each) for each in value]
    return value


class FakeHighlights:
    """HighlightRepository's methods for a short's package, on one short in memory. A claim that raises rolls back
    what was changed in it."""

    def __init__(self, short: Short, sources: ShortSources = SOURCES, titles: set[str] = frozenset()):
        self.short = short
        self.sources = sources
        self.titles = titles
        self.package_path: str | None = None

    @contextmanager
    def claim_next_short(self, state: ShortState, short_id: int | None = None, skip: Collection[int] = ()):
        before = self.short
        taken = self.short.state == state and short_id in (None, self.short.id) and self.short.id not in skip
        try:
            yield self.short if taken else None
        except BaseException:
            self.short = before
            raise

    def short_sources(self, short_id: int) -> ShortSources:
        return self.sources

    def short_titles(self) -> set[str]:
        return self.titles

    def save_short_metadata(self, short_id: int, metadata: dict, version: int) -> None:
        assert (self.short.state, self.short.metadata, version) == (ShortState.RENDERED, None, FORMAT_VERSION)
        self.short = dataclasses.replace(self.short, metadata=as_jsonb(json.loads(json.dumps(metadata))))

    def mark_short_ready(self, short_id: int, package_path: str, video_path: str) -> None:
        assert self.short.state == ShortState.RENDERED and self.short.metadata is not None
        self.short = dataclasses.replace(self.short, state=ShortState.READY, video_path=video_path)
        self.package_path = package_path

    def mark_metadata_failed(self, short_id: int, error: str) -> None:
        assert self.short.state == ShortState.RENDERED
        self.short = dataclasses.replace(self.short, state=ShortState.FAILED, failed_stage=ShortStage.METADATA,
                                         error=error)


class FakeLlm:
    def __init__(self, *answers: ShortDraft | LlmError):
        self.answers = list(answers)

    def __call__(self, instructions: str, question: str) -> ShortDraft:
        answer = self.answers.pop(0)
        if isinstance(answer, LlmError):
            raise answer
        return answer


@pytest.fixture(scope="module")
def made(tmp_path_factory) -> tuple[Path, ShortMedia]:
    """A tiny short as the editor makes one, and what it measured on it."""
    path = tmp_path_factory.mktemp("made") / "short.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=72x128:rate=30:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
    ], check=True)
    return path, ShortMedia(72, 128, 30.0, 1.0, path.stat().st_size)


@pytest.fixture(autouse=True)
def no_ffmpeg(monkeypatch):
    """The package never encodes the video again: only ffprobe runs."""
    probe = media.run

    def only_ffprobe(command: list[str]) -> str:
        assert command[0] == "ffprobe", f"ffmpeg ran: {command}"
        return probe(command)
    monkeypatch.setattr(media, "run", only_ffprobe)


@pytest.fixture
def shorts_dir(tmp_path, made) -> Path:
    """folders.shorts with the short rendered."""
    folder = tmp_path / "shorts"
    (folder / "rendered" / KEY).mkdir(parents=True)
    shutil.copy(made[0], folder / "rendered" / KEY / "short.mp4")
    return folder


@pytest.fixture
def db(made) -> FakeHighlights:
    return FakeHighlights(Short(1, 3, KEY, ShortState.RENDERED, {}, ShortLayout.BLURRED_BACKGROUND, None,
                                tuple(source.play for source in SOURCES.plays), attempts=1,
                                video_path=f"rendered/{KEY}/short.mp4", media=made[1]))


def package(db: FakeHighlights, shorts_dir: Path, *answers: ShortDraft | LlmError,
            settings: MetadataJobSettings = SETTINGS) -> None:
    package_next(db, shorts_dir, settings, FakeLlm(*answers))


def listing(*players: str) -> MetadataJobSettings:
    """The settings, with the scraper's list of `players`."""
    return SETTINGS.model_copy(update={"scraper": SETTINGS.scraper.model_copy(update={"players": list(players)})})


def ready_files(shorts_dir: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted((shorts_dir / READY_DIR_NAME / KEY).iterdir())}


def test_a_rendered_short_gets_its_whole_package_in_ready_and_is_marked_ready(db, shorts_dir, made):
    package(db, shorts_dir, DRAFT)

    files = ready_files(shorts_dir)
    assert list(files) == ["metadata.json", "metadata.txt", "short.mp4"]
    assert files["short.mp4"] == made[0].read_bytes()
    assert not (shorts_dir / "rendered" / KEY).exists()
    assert (db.short.state, db.short.video_path, db.package_path) == (
        ShortState.READY, f"ready/{KEY}/short.mp4", f"ready/{KEY}")
    document = json.loads(files["metadata.json"])
    caption = "SirRex no perdona en esta partida 🔥 ¡Síguenos para ver más!"
    assert document == {
        "version": 2,
        "short_key": KEY,
        "match": {"ballchasing_id": str(UUID(int=3))},
        "video_id": 7,
        "player": {"name": "SirRex"},
        "language": "es",
        "video": {"file": "short.mp4", "width": 72, "height": 128, "fps": 30.0, "duration_seconds": 1.0,
                  "size_bytes": made[1].size_bytes},
        "goals": 2,
        "plays": [
            {"order": 1, "goal": {"order": 1, "replay_frame": 840},
             "start_seconds": 2.0, "goal_seconds": 14.0, "end_seconds": 17.0},
            {"order": 2, "goal": {"order": 2, "replay_frame": 1700},
             "start_seconds": 21.5, "goal_seconds": 33.5, "end_seconds": 36.5},
        ],
        "youtube": {"title": "SirRex no tiene freno", "description": f"{caption}\n\n#RocketLeague #Shorts #SSL #RL",
                    "hashtags": ["#RocketLeague", "#Shorts", "#SSL", "#RL"]},
        "instagram": {"caption": f"SirRex no tiene freno\n\n{caption}\n\n#RocketLeague #Reels #SSL #Gaming",
                      "hashtags": ["#RocketLeague", "#Reels", "#SSL", "#Gaming"]},
        "tiktok": {"caption": f"SirRex no tiene freno\n\n{caption}\n\n#RocketLeague #SSL #fyp #gaming",
                   "hashtags": ["#RocketLeague", "#SSL", "#fyp", "#gaming"]},
    }
    assert "76561198000000001" not in files["metadata.json"].decode()
    assert str(shorts_dir) not in files["metadata.json"].decode() + files["metadata.txt"].decode()
    assert files["metadata.txt"].decode() == (
        "YouTube Shorts\n==============\n\n"
        f"Title:\nSirRex no tiene freno\n\nDescription:\n{document['youtube']['description']}\n\n\n"
        f"Instagram Reels\n===============\n\n{document['instagram']['caption']}\n\n\n"
        f"TikTok\n======\n\n{document['tiktok']['caption']}\n"
    )


def test_a_short_of_a_match_in_no_video_is_packaged_without_one(db, shorts_dir):
    db.sources = dataclasses.replace(SOURCES, video_id=None, player=None)

    package(db, shorts_dir, DRAFT)

    assert db.short.state == ShortState.READY
    document = json.loads(ready_files(shorts_dir)["metadata.json"])
    assert (document["video_id"], document["player"]) == (None, {"name": "SirRex"})


def test_the_other_shorts_of_its_video_stay_where_they_are(db, shorts_dir, made):
    other = shorts_dir / "rendered" / "v7-m4-01234567"
    other.mkdir()
    shutil.copy(made[0], other / "short.mp4")

    package(db, shorts_dir, DRAFT)

    assert [path.name for path in (shorts_dir / READY_DIR_NAME).iterdir()] == [KEY]
    assert [path.name for path in other.iterdir()] == ["short.mp4"]


def test_a_retry_after_its_text_was_saved_gives_the_same_text_without_asking_the_llm(db, shorts_dir, capsys):
    video = shorts_dir / "rendered" / KEY / "short.mp4"
    away = video.rename(shorts_dir / "away.mp4")

    with pytest.raises(SystemExit) as exited:
        package(db, shorts_dir, DRAFT)

    assert exited.value.code == JobExit.SETUP
    assert f"The short's video was not found: {video}. Check folders.shorts" in capsys.readouterr().err
    assert (db.short.state, db.short.metadata["youtube"]["title"]) == (ShortState.RENDERED, "SirRex no tiene freno")
    saved = db.short.metadata
    away.rename(video)

    package(db, shorts_dir)

    assert db.short.state == ShortState.READY
    assert json.loads(ready_files(shorts_dir)["metadata.json"]) == json.loads(json.dumps(saved))
    assert "Text:      saved by an earlier run" in capsys.readouterr().out


def test_a_job_stopped_after_the_move_leaves_a_package_the_next_run_checks_and_keeps(db, shorts_dir, capsys,
                                                                                      monkeypatch):
    monkeypatch.setattr(db, "mark_short_ready", lambda *args: (_ for _ in ()).throw(RuntimeError("killed")))
    with pytest.raises(RuntimeError):
        package(db, shorts_dir, DRAFT)
    assert db.short.state == ShortState.RENDERED
    left = ready_files(shorts_dir)
    monkeypatch.setattr(db, "mark_short_ready", FakeHighlights.mark_short_ready.__get__(db))

    package(db, shorts_dir)

    assert db.short.state == ShortState.READY
    assert ready_files(shorts_dir) == left
    assert [path.name for path in (shorts_dir / READY_DIR_NAME).iterdir()] == [KEY]
    assert "Found:     the package of a stopped run, checked and kept" in capsys.readouterr().out


def test_text_files_a_stopped_job_half_wrote_are_written_again(db, shorts_dir):
    (shorts_dir / "rendered" / KEY / "metadata.json").write_text("{")

    package(db, shorts_dir, DRAFT)

    assert json.loads(ready_files(shorts_dir)["metadata.json"])["short_key"] == KEY


def test_a_short_whose_video_changed_since_it_was_made_fails_at_the_metadata_stage(db, shorts_dir, made):
    with (shorts_dir / "rendered" / KEY / "short.mp4").open("ab") as video:
        video.write(b"x")

    package(db, shorts_dir, DRAFT)

    assert (db.short.state, db.short.failed_stage) == (ShortState.FAILED, ShortStage.METADATA)
    assert f"is {made[1].size_bytes + 1:,} bytes, not the {made[1].size_bytes:,} it had when it was made" in (
        db.short.error)
    assert not (shorts_dir / READY_DIR_NAME).exists()


def test_a_short_with_other_files_next_to_its_video_fails(db, shorts_dir):
    (shorts_dir / "rendered" / KEY / "label.png").touch()

    package(db, shorts_dir, DRAFT)

    assert db.short.state == ShortState.FAILED
    assert db.short.error.endswith("can't be packaged: its folder also holds label.png.")


def test_a_folder_in_ready_that_is_not_the_short_s_package_fails_it(db, shorts_dir):
    (shorts_dir / READY_DIR_NAME / KEY).mkdir(parents=True)
    (shorts_dir / READY_DIR_NAME / KEY / "notes.txt").touch()

    package(db, shorts_dir, DRAFT)

    assert db.short.state == ShortState.FAILED
    assert "is not the package of this short: it holds notes.txt, not metadata.json, metadata.txt, short.mp4" in (
        db.short.error)
    assert (shorts_dir / "rendered" / KEY / "short.mp4").is_file()


def test_ffprobe_stopped_by_a_signal_leaves_the_short_for_a_retry(db, shorts_dir, monkeypatch):
    def killed(path: Path):
        raise media.failure(["ffprobe", str(path)], -9, "")
    monkeypatch.setattr(shorts, "probe_details", killed)

    with pytest.raises(SystemExit) as exited:
        package(db, shorts_dir, DRAFT)

    assert exited.value.code == JobExit.TEMPORARY
    assert (db.short.state, db.short.metadata is not None) == (ShortState.RENDERED, True)


def test_the_title_repeats_none_of_the_shorts_titles_while_one_is_left(db, shorts_dir):
    phrases = SETTINGS.metadata.shorts.several_goals_phrases
    titles = [fill(phrase, name="SirRex", goals=2) for phrase in phrases]
    db.titles = set(titles[1:])

    hashtagged = ShortDraft(titles=["{name} #golazo"] * TITLES, caption=DRAFT.caption)
    package(db, shorts_dir, *[hashtagged] * (SETTINGS.metadata.llm.retries + 1))

    assert db.short.metadata["youtube"]["title"] == titles[0]


def test_the_name_is_the_video_s_player_s_when_no_player_is_marked_as_recorded(db, shorts_dir):
    db.sources = dataclasses.replace(SOURCES, players=(MatchPlayer("Rival", "orange"),))

    package(db, shorts_dir, DRAFT)

    assert db.short.metadata["player"] == {"name": "tom"}


def test_the_name_is_the_one_the_scraper_s_list_gives_the_video_s_player(db, shorts_dir):
    package(db, shorts_dir, DRAFT, settings=listing("Dark(?) | steam:76561198000000001"))

    assert db.short.metadata["player"] == {"name": "Dark(?)"}
    assert db.short.metadata["youtube"]["title"] == "Dark(?) no tiene freno"


def test_the_name_of_a_short_whose_match_is_in_no_video_comes_from_its_pov_s_account(db, shorts_dir):
    pov = MatchPlayer("Sir<Rex>", "blue", pov=True, platform="epic", platform_id="ab12")
    db.sources = dataclasses.replace(SOURCES, players=(PLAYERS[0], pov), video_id=None, player=None)

    package(db, shorts_dir, DRAFT, settings=listing("Zen | epic:ab12"))

    assert db.short.metadata["player"] == {"name": "Zen"}


def test_a_private_short_s_package_has_the_hashtags_of_private_matches(db, shorts_dir):
    db.sources = dataclasses.replace(SOURCES, playlist=PRIVATE_PLAYLIST)

    package(db, shorts_dir, DRAFT)

    private = SETTINGS.metadata.private
    assert db.short.metadata["youtube"]["hashtags"] == private.youtube_hashtags
    assert db.short.metadata["instagram"]["hashtags"] == private.instagram_hashtags
    assert db.short.metadata["tiktok"]["hashtags"] == private.tiktok_hashtags


@pytest.mark.parametrize("sources, error", [
    (dataclasses.replace(SOURCES, playlist=None),
     "Its match's playlist, None, is not one of ranked-doubles, private, so what its text can say is unknown."),
    (dataclasses.replace(SOURCES, players=(MatchPlayer("<#>", "blue", pov=True),)),
     "The player's name '< >' has nothing a title can show."),
    (dataclasses.replace(SOURCES, players=(MatchPlayer("Rival", "orange"),), video_id=None, player=None),
     "Its match has no POV player and is in no video, so its player's name is unknown."),
])
def test_a_short_whose_name_or_kind_is_unknown_fails_without_text(db, shorts_dir, sources, error):
    db.sources = sources

    package(db, shorts_dir, DRAFT)

    assert (db.short.state, db.short.failed_stage, db.short.metadata, db.short.error) == (
        ShortState.FAILED, ShortStage.METADATA, None, error)
    assert (shorts_dir / "rendered" / KEY / "short.mp4").is_file()


def test_nothing_is_done_without_a_rendered_short(db, shorts_dir, capsys):
    db.short = dataclasses.replace(db.short, state=ShortState.PENDING_RENDER)

    package(db, shorts_dir)

    assert capsys.readouterr().out == "No rendered shorts waiting for their package.\n"


def run_job(monkeypatch, *arguments: str, settings: MetadataJobSettings = SETTINGS, **env: str) -> None:
    monkeypatch.setenv("METADATA_SETTINGS", settings.model_dump_json())
    monkeypatch.setenv("LLM_URL", "http://ollama:11434")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["create_metadata.py", *arguments])
    create_metadata.main()


def test_shorts_only_with_shorts_off_stops_with_setup(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exited:
        run_job(monkeypatch, "--shorts-only", settings=EXAMPLE)

    assert exited.value.code == JobExit.SETUP
    assert "shorts are off. Set shorts.enabled = true" in capsys.readouterr().err


def test_the_shorts_only_check_needs_the_db_and_folders_shorts_but_no_badge(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("ASSETS_DIR", raising=False)
    monkeypatch.setattr(shorts.HighlightRepository, "check_connection", classmethod(lambda cls: None))

    run_job(monkeypatch, "--check", "--shorts-only", SHORTS_DIR=str(tmp_path))
    assert capsys.readouterr().out.startswith("Ready:")

    with pytest.raises(SystemExit) as exited:
        run_job(monkeypatch, "--check", "--shorts-only", SHORTS_DIR=str(tmp_path / "missing"))
    assert exited.value.code == JobExit.SETUP


def test_a_short_to_skip_is_left_alone(db, shorts_dir, capsys):
    package_next(db, shorts_dir, SETTINGS, FakeLlm(), skip={db.short.id})

    assert db.short.state == ShortState.RENDERED
    assert capsys.readouterr().out == "No rendered shorts waiting for their package.\n"


@pytest.mark.parametrize(("value", "expected"), [("", set()), ("7", {7}), ("7,12", {7, 12})])
def test_the_shorts_to_skip_come_from_the_environment(monkeypatch, value, expected):
    monkeypatch.setenv("SKIP_SHORTS", value)
    assert shorts_to_skip() == expected


def test_there_is_no_short_to_skip_without_the_variable(monkeypatch):
    monkeypatch.delenv("SKIP_SHORTS", raising=False)
    assert shorts_to_skip() == set()


def test_shorts_to_skip_that_are_no_ids_stop_the_job_with_setup(monkeypatch, capsys):
    monkeypatch.setenv("SKIP_SHORTS", "7,x")

    with pytest.raises(SystemExit) as exited:
        shorts_to_skip()

    assert exited.value.code == JobExit.SETUP
    assert "SKIP_SHORTS must be the IDs of shorts separated by commas, not '7,x'." in capsys.readouterr().err
