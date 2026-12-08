from pathlib import Path

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchFile, MatchFolder

from clean_files import FOLDER_ENV, EmptyFolder, delete_files, empty_folders, load_folders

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
