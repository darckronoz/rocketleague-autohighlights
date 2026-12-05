"""Delete the files of every uploaded match, which YouTube no longer needs, and mark each match as cleaned."""

import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from autohighlights_common.jobs import exit_on_error, require_env
from autohighlights_common.matches import Match, MatchFile, MatchFolder, MatchRepository, MatchStatus

FOLDER_ENV = {
    MatchFolder.REPLAYS: "REPLAYS_DIR",
    MatchFolder.RENDERS: "RENDERS_DIR",
    MatchFolder.EDITS: "EDITS_DIR",
    MatchFolder.THUMBNAILS: "THUMBNAILS_DIR",
}
GB = 1024**3


@dataclass
class Cleanup:
    """The files deleted, with their size in bytes, and the files that were already gone."""

    deleted: dict[Path, int] = field(default_factory=dict)
    missing: list[Path] = field(default_factory=list)

    @property
    def freed(self) -> int:
        return sum(self.deleted.values())


def load_folders() -> dict[MatchFolder, Path]:
    """Each data folder, which must exist: deleting from a wrong folder would find nothing and still clean the match."""
    folders = {folder: Path(require_env(name)) for folder, name in FOLDER_ENV.items()}
    for folder, path in folders.items():
        if not path.is_dir():
            sys.exit(f"{FOLDER_ENV[folder]} is not a folder: {path}")
    return folders


def file_path(folders: Mapping[MatchFolder, Path], file: MatchFile) -> Path:
    """The file's path in its folder. Its name must be a bare file name, so nothing outside the folder is deleted."""
    if file.name in ("", ".", "..") or Path(file.name).name != file.name:
        raise ValueError(f"Not a file name: {file.name!r}")
    return folders[file.folder] / file.name


def delete_files(files: Iterable[MatchFile], folders: Mapping[MatchFolder, Path]) -> Cleanup:
    cleanup = Cleanup()
    for file in files:
        path = file_path(folders, file)
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            cleanup.missing.append(path)
        else:
            cleanup.deleted[path] = size
    return cleanup


def report(match: Match, cleanup: Cleanup) -> None:
    print(f"Match:    {match.ballchasing_id}")
    for path, size in cleanup.deleted.items():
        print(f"Deleted:  {path} ({size:,} bytes)")
    for path in cleanup.missing:
        print(f"Missing:  {path}")
    print(f"Freed:    {cleanup.freed / GB:.2f} GB")


def main() -> None:
    folders = load_folders()
    cleaned = freed = 0

    with exit_on_error(), MatchRepository.from_env() as matches:
        while True:
            # Each match commits on its own. If deleting fails, it stays uploaded and the next run tries again.
            with matches.claim_next(MatchStatus.UPLOADED) as match:
                if match is None:
                    break
                cleanup = delete_files(matches.files(match.id), folders)
                matches.update_status(match.id, MatchStatus.CLEANED)
            report(match, cleanup)
            cleaned += 1
            freed += cleanup.freed

    if cleaned:
        print(f"Cleaned:  {cleaned} {'match' if cleaned == 1 else 'matches'}, {freed / GB:.2f} GB freed")
    else:
        print("No uploaded matches to clean.")


if __name__ == "__main__":
    main()
