"""Delete the files of every uploaded match, which YouTube no longer needs, and mark each match as cleaned. Then
delete the files of every failed match, which keeps its status and error."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from autohighlights_common.jobs import JobExit, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import Match, MatchFile, MatchFolder, MatchRepository, MatchStatus

FOLDER_ENV = {
    MatchFolder.REPLAYS: "REPLAYS_DIR",
    MatchFolder.RENDERS: "RENDERS_DIR",
    MatchFolder.EDITS: "EDITS_DIR",
    MatchFolder.THUMBNAILS: "THUMBNAILS_DIR",
}
GB = 1024**3


class EmptyFolder(Exception):
    """A match has files in a folder that was empty when the run started: most likely the wrong folder is mounted."""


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
            exit_job(JobExit.SETUP, f"{FOLDER_ENV[folder]} is not a folder: {path}")
    return folders


def empty_folders(folders: Mapping[MatchFolder, Path]) -> set[MatchFolder]:
    """The folders with nothing in them. Docker creates a missing host folder empty when it mounts it."""
    return {folder for folder, path in folders.items() if next(path.iterdir(), None) is None}


def file_path(folders: Mapping[MatchFolder, Path], file: MatchFile) -> Path:
    """The file's path in its folder. Its name must be a bare file name, so nothing outside the folder is deleted."""
    if file.name in ("", ".", "..") or Path(file.name).name != file.name:
        raise ValueError(f"Not a file name: {file.name!r}")
    return folders[file.folder] / file.name


def delete_files(files: Iterable[MatchFile], folders: Mapping[MatchFolder, Path],
                 empty: Collection[MatchFolder]) -> Cleanup:
    """Delete the match's files. Nothing is deleted if a name is not a bare file name, or if a file is in a folder that
    was empty when the run started: that folder cannot hold the file, so it is likely the wrong one."""
    paths = []
    for file in files:
        if file.folder in empty:
            raise EmptyFolder(
                f"The {file.folder} folder {folders[file.folder]} was empty when the run started, but {file.name} is "
                f"recorded in it. Check {file.folder.name}_HOST_DIR."
            )
        paths.append(file_path(folders, file))
    cleanup = Cleanup()
    for path in paths:
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            cleanup.missing.append(path)
        else:
            cleanup.deleted[path] = size
    return cleanup


def clean_matches(matches: MatchRepository, folders: Mapping[MatchFolder, Path], empty: Collection[MatchFolder],
                  failed: bool) -> list[Cleanup]:
    """Delete the files of each uploaded match, or with `failed` of each failed match that still has files recorded,
    one match at a time. An uploaded match is then set to cleaned. A failed match stays failed, with its error, and
    its rows in match_files go, so it isn't taken again."""
    cleanups = []
    while True:
        claim = matches.claim_next_failed_with_files() if failed else matches.claim_next(MatchStatus.UPLOADED)
        # Each match commits on its own. If deleting fails, it stays as it was and the next run tries again.
        with claim as match:
            if match is None:
                return cleanups
            try:
                cleanup = delete_files(matches.files(match.id), folders, empty)
            except EmptyFolder as error:
                done_by_hand = "delete its rows in match_files" if failed else "set it to 'cleaned'"
                exit_job(JobExit.SETUP, f"Match {match.ballchasing_id} not cleaned: {error} If you deleted its files "
                                        f"by hand, {done_by_hand} yourself.")
            if failed:
                matches.forget_files(match.id)
            else:
                matches.update_status(match.id, MatchStatus.CLEANED)
        report(match, cleanup, failed)
        cleanups.append(cleanup)


def total(uploaded: Collection[Cleanup], failed: Collection[Cleanup]) -> str:
    """The run's last line: how many matches of each kind it cleaned, and the space it freed."""
    if not uploaded and not failed:
        return "No uploaded or failed matches to clean."
    kinds = [f"{len(cleanups)} {kind}" for kind, cleanups in (("uploaded", uploaded), ("failed", failed)) if cleanups]
    count = len(uploaded) + len(failed)
    freed = sum(cleanup.freed for cleanup in [*uploaded, *failed])
    return f"Cleaned:  {' and '.join(kinds)} {'match' if count == 1 else 'matches'}, {freed / GB:.2f} GB freed"


def report(match: Match, cleanup: Cleanup, failed: bool) -> None:
    print(f"Match:    {match.ballchasing_id}{' (failed)' if failed else ''}")
    for path, size in cleanup.deleted.items():
        print(f"Deleted:  {path} ({size:,} bytes)")
    for path in cleanup.missing:
        print(f"Missing:  {path}")
    print(f"Freed:    {cleanup.freed / GB:.2f} GB")


def main() -> None:
    check = parse_job_arguments(__doc__).check
    folders = load_folders()

    if check:
        with exit_on_error():
            MatchRepository.check_connection()
        print("Ready:    the DB accepts the settings, and the four data folders are there.")
        return
    with exit_on_error(), MatchRepository.from_env() as matches:
        # Taken before deleting anything: this run's deletions can empty a folder.
        empty = empty_folders(folders)
        uploaded = clean_matches(matches, folders, empty, failed=False)
        failed = clean_matches(matches, folders, empty, failed=True)

    print(total(uploaded, failed))


if __name__ == "__main__":
    main()
