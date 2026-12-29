"""The title, description and thumbnail of a top. Needs ffmpeg, ffprobe and Playwright's Chromium."""

import random
import re
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from itertools import accumulate, pairwise
from pathlib import Path
from uuid import UUID

import pytest
from PIL import Image
from playwright.sync_api import Error as BrowserError

from autohighlights_common.highlights import (
    FrameTimeStatus,
    GoalScore,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    ShotSurface,
)
from autohighlights_common.jobs import JobExit
from autohighlights_common.media import VideoInfo
from autohighlights_common.settings import MetadataJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import ClipView, Top, TopClip, TopGoal

import top_metadata
from errors import MetadataFailed
from top_metadata import frame_seconds, not_ready, goals_end, write_text

EXAMPLE = example_settings(MetadataJobSettings)
SETTINGS = EXAMPLE.model_copy(update={
    "scraper": EXAMPLE.scraper.model_copy(update={"players": ["Zen | steam:1"]})})
TEXTS = SETTINGS.metadata.top
LISTED = SETTINGS.scraper.listed_names
CLIP = TopClip("replay.mp4", None, -2.0, -1.0, -0.25)
CLIPS = {ClipView.PLAYER: TopClip("player.mp4", "player.boost.csv", -30.0, -3.0, -0.5), ClipView.REPLAY: CLIP}
# When the goals of a real top of 20 start, and when the last one ends, to the second.
REAL_STARTS = [0, 39, 67, 107, 146, 186, 206, 234, 274, 313, 353, 393, 432, 472, 512, 549, 589, 624, 664, 704]
REAL_END = 725


def goal(event_id: int, name: str, start: float | None, platform_id: str = "9") -> TopGoal:
    scorer = ReplayPlayer(f"k{event_id}", name, "blue", "steam", platform_id, "")
    event = ReplayEvent(1, 300, name, "blue", ScorerMatch.RESOLVED, scorer, False, FrameTimeStatus.OK, -40.0,
                        score=GoalScore(ShotSurface.AIR, 400.0, 0, 2), id=event_id)
    return TopGoal(event, event_id, UUID(int=event_id), "https://example/replay", datetime.now(UTC), 1,
                   start_seconds=start)


TOP = Top(4, 7, 3, (goal(11, "smurf", 75.2, "1"), goal(12, "<b>#1 fan", 40.0), goal(13, "Rival", 0.0)),
          video="top-4.mp4")


def test_the_texts_have_the_top_s_number_and_a_line_per_goal_in_the_order_they_play():
    text = write_text(TOP, 100.0, TEXTS, LISTED)

    assert (text.chapters, text.joined) == (3, ())
    assert text.title == "Mejores goles de la semana #7 | rocket league compilation"
    assert text.description == (
        "Recopilación con los 3 mejores goles de los videos del canal, del puesto 3 al número 1 🚀\n\n"
        "0:00 Top 3: Rival\n"
        "0:40 Top 2: b 1 fan\n"
        "1:16 Top 1: Zen\n\n"
        "¿Cuál fue tu gol favorito? Te leemos en los comentarios 👇\n\n"
        "Suscríbete y no te pierdas el próximo top 🔔")


def test_the_texts_of_20_goals_fit_youtube_with_the_longest_names():
    goals = tuple(goal(place, "🚀" * 32, 4000.0 - place * 45) for place in range(1, 21))

    text = write_text(replace(TOP, number=9999, goal_count=20, goals=goals), 4000.0, TEXTS, LISTED)

    assert len(text.title) <= 100
    assert len(text.description.encode()) <= 5000
    assert text.description.count("🚀" * 32) == 20


@pytest.mark.parametrize("change, error", [
    ({"title": "x" * 100 + "{number}"}, "The title is longer than YouTube's 100 characters"),
    ({"call": "x" * 5000}, "more than YouTube's 5,000"),
])
def test_texts_youtube_would_refuse_fail_and_say_what_to_shorten(change, error):
    with pytest.raises(MetadataFailed, match=error):
        write_text(TOP, 100.0, TEXTS.model_copy(update=change), LISTED)


def top_with(starts: list[float]) -> Top:
    """A top whose goals start at `starts`, from the last place to the first."""
    count = len(starts)
    return replace(TOP, goal_count=count, goals=tuple(
        goal(place, f"player{place}", starts[count - place]) for place in range(1, count + 1)))


def check_chapters(description: str, end: float, goals: int) -> list[int]:
    """Read the description as YouTube does, check that it makes chapters of it, each goal in one, and return when they
    start."""
    lines = [line for line in description.splitlines() if re.match(r"\d+:\d\d", line)]
    starts = [sum(int(part) * 60 ** power for power, part in enumerate(reversed(line.split()[0].split(":"))))
              for line in lines]
    assert starts[0] == 0 and len(starts) >= 3
    assert all(after - before >= 10 for before, after in pairwise([*starts, end]))
    assert [int(place) for line in lines for place in re.findall(r"Top (\d+):", line)] == list(range(goals, 0, -1))
    return starts


def test_a_real_top_has_a_chapter_per_goal():
    text = write_text(top_with(REAL_STARTS), REAL_END, TEXTS, LISTED)

    assert check_chapters(text.description, REAL_END, 20) == REAL_STARTS
    assert (text.chapters, text.joined) == (20, ())


def test_any_top_follows_youtube_s_rules_for_chapters():
    lengths = random.Random(50)
    joined = 0
    for _ in range(500):
        # Up to over an hour, with goals from 4 s, which only odd settings give.
        longest = lengths.choice([12, 40, 240])
        *starts, end = accumulate((lengths.uniform(4, longest) for _ in range(20)), initial=0.0)
        text = write_text(top_with(starts), end, TEXTS, LISTED)
        assert len(check_chapters(text.description, end, 20)) == text.chapters
        joined += bool(text.joined)
    assert 0 < joined < 500


def test_a_goal_too_short_shares_the_next_one_s_chapter():
    text = write_text(top_with([0, 20, 25.5, 60, 90]), 120, TEXTS, LISTED)

    assert text.description.split("\n\n")[1] == (
        "0:00 Top 5: player5\n0:20 Top 4: player4 + Top 3: player3\n1:00 Top 2: player2\n1:30 Top 1: player1")
    assert (text.chapters, text.joined) == (4, ((4, 3),))


def test_the_job_says_which_goals_share_a_chapter_and_warns_when_too_few_are_left(folders, tops, monkeypatch, capsys):
    tops.top = replace(TOP, goals=tuple(replace(each, start_seconds=start)
                                        for each, start in zip(TOP.goals, (30.0, 4.0, 0.0))))

    run_job(monkeypatch)

    out = capsys.readouterr().out
    assert "Chapters:  2\nJoined:    #3, #2 share a chapter: YouTube's last at least 10 s.\n" in out
    assert "Warning:   YouTube will show no chapters: it needs at least 3." in out
    assert "0:00 Top 3: Rival + Top 2: b 1 fan" in tops.calls[0][2]


@pytest.mark.parametrize("before, seconds", [(0.4, 8.6), (1.0, 8.0), (3.0, 8.0)])
def test_the_frame_is_before_the_goal_but_never_before_what_the_clip_shows(before, seconds):
    assert frame_seconds(CLIP, VideoInfo(10.0, 60, 2560, 1440), before) == pytest.approx(seconds)


def test_a_top_that_is_not_ready_says_what_it_waits_for(tmp_path):
    done = replace(TOP, title="Top", description="Goals", thumbnail="top-4.png")

    assert not_ready(None, {}, tmp_path) == "No top is in progress."
    assert not_ready(replace(TOP, goal_count=5), CLIPS, tmp_path) == "Top 7 waits for 2 more goals."
    waits_for_video = "Top 7 waits for its video: --job top_edit makes it."
    assert not_ready(replace(TOP, video=None), CLIPS, tmp_path) == waits_for_video
    assert not_ready(replace(TOP, goals=(*TOP.goals[:2], goal(14, "new", None))), CLIPS, tmp_path) == waits_for_video
    for view in ClipView:
        assert not_ready(TOP, {view: CLIPS[view]}, tmp_path) == (
            "Top 7 waits for the clips of its best goal: --job top_record records them.")
    assert not_ready(TOP, CLIPS, tmp_path) is None
    # Without its thumbnail's file, it is made again.
    assert not_ready(done, CLIPS, tmp_path) is None
    (tmp_path / "top-4.png").touch()
    assert "already has its title" in not_ready(done, CLIPS, tmp_path)


class FakeTops:
    """The DB, with TOP in progress."""

    def __init__(self):
        self.top: Top | None = TOP
        self.calls = []

    def from_env(self):
        return nullcontext(self)

    def check_connection(self):
        self.calls.append("check")

    def unfinished_top(self):
        return self.top

    def clips(self, top_id):
        return {(11, view): clip for view, clip in CLIPS.items()} | {(12, ClipView.REPLAY): CLIP}

    def set_metadata(self, *saved):
        self.calls.append(saved)


@pytest.fixture
def tops(monkeypatch) -> FakeTops:
    tops = FakeTops()
    monkeypatch.setattr(top_metadata, "TopRepository", tops)
    return tops


@pytest.fixture
def folders(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """folders.renders with the replay of the best goal, red until 0.5 s before it and then blue, and
    folders.thumbnails."""
    renders, thumbnails, assets = (tmp_path / name for name in ("renders", "thumbnails", "assets"))
    for name, folder in (("RENDERS_DIR", renders), ("THUMBNAILS_DIR", thumbnails), ("ASSETS_DIR", assets)):
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-filter_complex",
        "color=c=red:s=640x360:r=30:d=1.5[a];color=c=blue:s=640x360:r=30:d=1.5[b];[a][b]concat=n=2:v=1:a=0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(renders / CLIP.video)], check=True)
    Image.new("RGBA", (200, 120), (255, 255, 255, 255)).save(assets / SETTINGS.metadata.badge)
    return renders, thumbnails


def run_job(monkeypatch, *args: str) -> None:
    monkeypatch.setenv("METADATA_SETTINGS", SETTINGS.model_dump_json())
    monkeypatch.setattr(sys, "argv", ["top_metadata.py", *args])
    top_metadata.main()


def test_the_job_saves_the_texts_and_a_thumbnail_of_the_best_goal(folders, tops, monkeypatch):
    _, thumbnails = folders

    run_job(monkeypatch)

    text = write_text(TOP, goals_end(TOP, CLIPS), TEXTS, LISTED)
    assert tops.calls == [(4, text.title, text.description, "top-4.png")]
    with Image.open(thumbnails / "top-4.png") as picture:
        assert picture.size == (1280, 720)
        # Beside the slab, the frame of 0.4 s before the goal.
        red, _, blue = picture.convert("RGB").getpixel((930, 360))
    assert blue > 150 and red < 80
    assert not list((thumbnails / ".partial").iterdir())


def test_a_thumbnail_over_youtube_s_limit_is_drawn_smaller(folders, tops, monkeypatch):
    draw, widths = top_metadata.draw_page, []

    def spy(name, frame, badge, texts, language, width, out):
        widths.append(width)
        draw(name, frame, badge, texts, language, width, out)
        if width > 1200:
            out.write_bytes(bytes(top_metadata.MAX_THUMBNAIL_BYTES + 1))

    monkeypatch.setattr(top_metadata, "draw_page", spy)
    run_job(monkeypatch)

    assert widths == [1280, 1216, 1152]
    with Image.open(folders[1] / "top-4.png") as picture:
        assert picture.size == (1152, 648)


def failure(monkeypatch) -> int | str:
    with pytest.raises(SystemExit) as exited:
        run_job(monkeypatch)
    return exited.value.code


def test_a_failure_saves_nothing_and_its_exit_code_says_what_kind_it_is(folders, tops, monkeypatch, capsys):
    renders, thumbnails = folders

    def crash(*_):
        raise BrowserError("Target closed")

    with monkeypatch.context() as patch:
        patch.setattr(top_metadata, "draw_page", crash)
        assert failure(monkeypatch) == JobExit.TEMPORARY
    (renders / CLIP.video).write_bytes(b"not a video")
    assert str(failure(monkeypatch)).startswith("The metadata of top 7 failed: ")
    (renders / CLIP.video).unlink()
    assert failure(monkeypatch) == JobExit.SETUP
    assert "The replay of goal #1 was not found" in capsys.readouterr().err

    assert tops.calls == [] and not list(thumbnails.glob("*.png"))
    assert not list((thumbnails / ".partial").iterdir())


def test_without_a_top_the_job_does_nothing(folders, tops, monkeypatch, capsys):
    tops.top = None

    run_job(monkeypatch)

    assert capsys.readouterr().out == "No top is in progress.\n" and tops.calls == []


def test_the_check_only_connects_to_the_db(folders, tops, monkeypatch, capsys):
    run_job(monkeypatch, "--check")

    assert tops.calls == ["check"] and capsys.readouterr().out.startswith("Ready:")
