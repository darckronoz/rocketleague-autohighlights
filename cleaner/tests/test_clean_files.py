from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from uuid import UUID

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import Match, MatchFile, MatchFolder, MatchProgress, MatchStatus, Player
from autohighlights_common.tops import FinishedTop
from autohighlights_common.videos import Video, VideoQueue, VideoStatus

from clean_files import (
    FOLDER_ENV,
    GB,
    Cleanup,
    EmptyFolder,
    clean,
    delete_files,
    empty_folders,
    failed_video,
    finished_top,
    load_folders,
    total,
    unused_match,
    uploaded_video,
)

MATCH = "b39df974-7911-4c08-840f-2b64698264a4"
OTHER_MATCH = "d5cafd76-1482-4ab3-b7e8-ada728b7aff1"


@pytest.fixture
def folders(tmp_path: Path) -> dict[MatchFolder, Path]:
    folders = {folder: tmp_path / folder.value for folder in MatchFolder}
    for path in folders.values():
        path.mkdir()
    return folders


def write(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def match_files() -> list[MatchFile]:
    return [
        MatchFile(MatchFolder.REPLAYS, f"{MATCH}.replay"),
        MatchFile(MatchFolder.RENDERS, f"{MATCH}.mp4"),
        MatchFile(MatchFolder.RENDERS, f"{MATCH}.boost.csv"),
        MatchFile(MatchFolder.RENDERS, f"{MATCH}.pov.csv"),
        MatchFile(MatchFolder.EDITS, f"{MATCH}.mp4"),
        MatchFile(MatchFolder.THUMBNAILS, f"{MATCH}.png"),
    ]


def test_delete_files_deletes_the_match_files_and_counts_their_bytes(folders):
    paths = [write(folders[file.folder] / file.name, size) for size, file in enumerate(match_files(), start=10)]

    cleanup = delete_files(match_files(), folders, set())

    assert not any(path.exists() for path in paths)
    assert cleanup.deleted == {path: size for size, path in enumerate(paths, start=10)}
    assert cleanup.missing == []
    assert cleanup.freed == sum(range(10, 16))


def test_delete_files_reports_the_files_already_gone(folders):
    replay = write(folders[MatchFolder.REPLAYS] / f"{MATCH}.replay", 5)

    cleanup = delete_files(match_files(), folders, set())

    assert cleanup.deleted == {replay: 5}
    assert cleanup.missing == [folders[file.folder] / file.name for file in match_files()[1:]]
    assert cleanup.freed == 5


def test_delete_files_leaves_every_other_file(folders):
    for file in match_files():
        write(folders[file.folder] / file.name, 1)
    kept = [
        write(folders[MatchFolder.RENDERS] / f"{OTHER_MATCH}.mp4", 1),
        write(folders[MatchFolder.EDITS] / f"{OTHER_MATCH}.mp4", 1),
        write(folders[MatchFolder.EDITS] / ".partial" / MATCH / "intro" / "00001.png", 1),
        write(folders[MatchFolder.RENDERS] / ".partial" / "obs recording.mp4", 1),
        write(folders[MatchFolder.THUMBNAILS] / f"{MATCH}.png.bak", 1),
    ]

    delete_files(match_files(), folders, set())

    assert all(path.exists() for path in kept)


def test_delete_files_deletes_nothing_when_a_file_is_in_a_folder_that_was_empty(folders):
    paths = [write(folders[file.folder] / file.name, 1) for file in match_files() if file.folder != MatchFolder.EDITS]

    with pytest.raises(EmptyFolder, match="Check EDITS_HOST_DIR"):
        delete_files(match_files(), folders, {MatchFolder.EDITS})

    assert all(path.exists() for path in paths)


def test_empty_folders_finds_the_folders_with_nothing_in_them(folders):
    write(folders[MatchFolder.RENDERS] / f"{MATCH}.mp4", 1)
    (folders[MatchFolder.THUMBNAILS] / ".partial").mkdir()

    assert empty_folders(folders) == {MatchFolder.REPLAYS, MatchFolder.EDITS}


@pytest.mark.parametrize("name", ["", ".", "..", f"../{MATCH}.mp4", f"sub/{MATCH}.mp4", f"/{MATCH}.mp4"])
def test_delete_files_refuses_a_name_that_is_not_a_bare_file_name(folders, name):
    target = write(folders[MatchFolder.RENDERS] / f"{MATCH}.mp4", 1)
    files = [MatchFile(MatchFolder.RENDERS, target.name), MatchFile(MatchFolder.EDITS, name)]

    with pytest.raises(ValueError, match="Not a file name"):
        delete_files(files, folders, set())

    assert target.exists()


def test_load_folders_reads_each_folder_from_its_variable(folders, monkeypatch):
    for folder, name in FOLDER_ENV.items():
        monkeypatch.setenv(name, str(folders[folder]))

    assert load_folders() == folders


def test_load_folders_exits_with_setup_when_a_folder_does_not_exist(folders, monkeypatch, capsys):
    for folder, name in FOLDER_ENV.items():
        monkeypatch.setenv(name, str(folders[folder]))
    monkeypatch.setenv("EDITS_DIR", str(folders[MatchFolder.EDITS] / "missing"))

    with pytest.raises(SystemExit) as exited:
        load_folders()

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.startswith("EDITS_DIR is not a folder")


class FakeMatches:
    """The videos and their matches, with the files recorded for each, and the queries the cleaner uses. `videos` maps
    each video's ID to its status and matches, and `unused` the ID of each match without a video to its status."""

    def __init__(self, videos: dict[int, tuple[VideoStatus, list[int]]], unused: dict[int, MatchStatus]):
        self.videos = {video_id: status for video_id, (status, _) in videos.items()}
        self.matches_of = {video_id: match_ids for video_id, (_, match_ids) in videos.items()}
        self.unused = unused
        self.of_video = {video_id: [MatchFile(MatchFolder.EDITS, f"video{video_id}.mp4")] for video_id in videos}
        self.of_match = {match_id: [MatchFile(MatchFolder.REPLAYS, f"{match_id}.replay"),
                                    MatchFile(MatchFolder.RENDERS, f"{match_id}.mp4")]
                         for match_id in [*(each for _, ids in videos.values() for each in ids), *unused]}

    @contextmanager
    def claim_next_video(self, queue: VideoQueue) -> Iterator[Video | None]:
        status = {VideoQueue.CLEAN: VideoStatus.UPLOADED, VideoQueue.CLEAN_FAILED: VideoStatus.FAILED}[queue]
        video_id = next((video_id for video_id in self.videos if self.videos[video_id] == status
                         and (queue == VideoQueue.CLEAN or self.of_video[video_id])), None)
        yield None if video_id is None else Video(video_id, Player("tom", "steam", "1"), tuple(
            Match(match_id, video_id, UUID(int=match_id), "https://example/replay", None)
            for match_id in self.matches_of[video_id]))

    @contextmanager
    def claim_next_unused_with_files(self) -> Iterator[tuple[int, MatchProgress] | None]:
        match_id = next((match_id for match_id in self.unused if self.of_match[match_id]), None)
        yield None if match_id is None else (match_id, MatchProgress(UUID(int=match_id), self.unused[match_id]))

    def video_files(self, video_id: int) -> list[MatchFile]:
        return self.of_video[video_id]

    def match_files(self, match_id: int) -> list[MatchFile]:
        return self.of_match[match_id]

    def update_video_status(self, video_id: int, status: VideoStatus) -> None:
        self.videos[video_id] = status

    def forget_video_files(self, video_id: int) -> None:
        self.of_video[video_id] = []
        self.of_match |= {match_id: [] for match_id in self.matches_of[video_id]}

    def forget_match_files(self, match_id: int) -> None:
        self.of_match[match_id] = []


@pytest.fixture
def matches() -> FakeMatches:
    return FakeMatches(
        {1: (VideoStatus.UPLOADED, [10, 11]), 2: (VideoStatus.FAILED, [20, 21]), 3: (VideoStatus.ASSEMBLING, [30]),
         4: (VideoStatus.INCOMPLETE, [40]), 5: (VideoStatus.UPLOADED, [50])},
        {60: MatchStatus.FAILED, 61: MatchStatus.PENDING})


def write_all(matches: FakeMatches, folders: dict[MatchFolder, Path]) -> None:
    """Every file recorded, 4 bytes each."""
    for files in [*matches.of_video.values(), *matches.of_match.values()]:
        for file in files:
            write(folders[file.folder] / file.name, 4)


def left(folders: dict[MatchFolder, Path]) -> set[str]:
    return {file.name for path in folders.values() for file in path.iterdir()}


def test_an_uploaded_video_is_cleaned_with_its_matches(folders, matches, capsys):
    write_all(matches, folders)
    everything = left(folders)

    cleanups = clean(partial(uploaded_video, matches), folders, set())

    assert [cleanup.freed for cleanup in cleanups] == [20, 12]
    assert everything - left(folders) == {
        "video1.mp4", "10.replay", "10.mp4", "11.replay", "11.mp4", "video5.mp4", "50.replay", "50.mp4"}
    assert (matches.videos[1], matches.videos[5]) == (VideoStatus.CLEANED, VideoStatus.CLEANED)
    assert capsys.readouterr().out.startswith("Video:    1 (tom)\nDeleted:  ")


def test_a_failed_video_is_cleaned_once_and_stays_failed(folders, matches, capsys):
    write_all(matches, folders)
    everything = left(folders)

    cleanups = clean(partial(failed_video, matches), folders, set())

    assert [cleanup.freed for cleanup in cleanups] == [20]
    assert everything - left(folders) == {"video2.mp4", "20.replay", "20.mp4", "21.replay", "21.mp4"}
    assert matches.videos[2] == VideoStatus.FAILED
    assert "Video:    2 (tom) (failed)" in capsys.readouterr().out
    assert clean(partial(failed_video, matches), folders, set()) == []


def test_a_match_that_no_video_uses_is_cleaned_once(folders, matches, capsys):
    write_all(matches, folders)
    everything = left(folders)

    cleanups = clean(partial(unused_match, matches), folders, set())

    assert [cleanup.freed for cleanup in cleanups] == [8, 8]
    assert everything - left(folders) == {"60.replay", "60.mp4", "61.replay", "61.mp4"}
    output = capsys.readouterr().out
    assert f"Match:    {UUID(int=60)} (failed)" in output and f"Match:    {UUID(int=61)} (pending)" in output
    assert clean(partial(unused_match, matches), folders, set()) == []


@pytest.mark.parametrize(("claim_next", "hint"), [
    (uploaded_video, "set it to 'cleaned'"),
    (failed_video, "delete its rows in video_files and those of its matches in match_files"),
    (unused_match, "delete its rows in match_files"),
])
def test_stops_with_setup_when_a_file_is_in_a_folder_that_was_empty(folders, matches, capsys, claim_next, hint):
    write_all(matches, folders)
    everything = left(folders)

    with pytest.raises(SystemExit) as exited:
        clean(partial(claim_next, matches), folders, {MatchFolder.RENDERS})

    assert exited.value.code == JobExit.SETUP
    assert left(folders) == everything
    assert matches.videos[1] == VideoStatus.UPLOADED and matches.of_video[2] and matches.of_match[60]
    assert f"Check RENDERS_HOST_DIR. If you deleted its files by hand, {hint} yourself." in capsys.readouterr().err


class FakeTops:
    """Top 1, which YouTube is done with, until it is cleaned."""

    def __init__(self, failed: bool = False):
        self.top: FinishedTop | None = FinishedTop(1, 1, failed, ("top1-7-player.mp4", "top1-7-player.boost.csv"),
                                                   "top-1.mp4", "top-1.png")

    @contextmanager
    def claim_finished(self) -> Iterator[FinishedTop | None]:
        yield self.top

    def mark_cleaned(self, top_id: int) -> None:
        self.top = None


def write_top(folders: dict[MatchFolder, Path]) -> set[str]:
    """The files of top 1, with those of a clip that is no longer recorded, and those of others. Returns the others."""
    for name in ("top1-7-player.mp4", "top1-7-player.boost.csv", "top1-8-replay.mp4"):
        write(folders[MatchFolder.RENDERS] / name, 4)
    write(folders[MatchFolder.EDITS] / "top-1.mp4", 4)
    write(folders[MatchFolder.THUMBNAILS] / "top-1.png", 4)
    others = {"top12-7-player.mp4", f"{MATCH}.mp4"}
    for name in others:
        write(folders[MatchFolder.RENDERS] / name, 4)
    return others


@pytest.mark.parametrize(("failed", "owner"), [(False, "Top:      1\n"), (True, "Top:      1 (failed)\n")])
def test_a_top_youtube_is_done_with_is_cleaned_once_with_every_clip(folders, capsys, failed, owner):
    others, tops = write_top(folders), FakeTops(failed)

    cleanups = clean(partial(finished_top, tops, folders[MatchFolder.RENDERS]), folders, set())

    assert [cleanup.freed for cleanup in cleanups] == [20] and tops.top is None
    assert left(folders) == others
    assert capsys.readouterr().out.startswith(owner)


def test_a_top_stays_as_it_was_when_a_folder_was_empty(folders, capsys):
    write_top(folders)
    everything, tops = left(folders), FakeTops()

    with pytest.raises(SystemExit) as exited:
        clean(partial(finished_top, tops, folders[MatchFolder.RENDERS]), folders, {MatchFolder.EDITS})

    assert exited.value.code == JobExit.SETUP and left(folders) == everything and tops.top
    assert "set its cleaned_at in tops yourself" in capsys.readouterr().err


@pytest.mark.parametrize(("sizes", "line"), [
    (([], [], [], []), "Nothing to clean."),
    (([GB], [], [], []), "Cleaned:  1 uploaded video. 1.00 GB freed"),
    (([GB, GB, GB], [GB // 2], [GB, GB], [GB]),
     "Cleaned:  3 uploaded videos, 1 failed video, 2 unused matches, 1 top. 6.50 GB freed"),
    (([], [], [GB], []), "Cleaned:  1 unused match. 1.00 GB freed"),
])
def test_total_counts_each_kind_and_the_space_freed(sizes, line):
    assert total(*([Cleanup(deleted={Path(f"file{index}"): size}) for index, size in enumerate(of_kind)]
                   for of_kind in sizes)) == line
