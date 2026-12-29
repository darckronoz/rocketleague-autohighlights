"""Delete the files of every uploaded video and of its matches, which YouTube no longer needs, and mark each video as
cleaned. Then delete those of every failed video, those of every match that no video uses: it failed, or its video let it
go, and those of every top that YouTube finished processing, or could not process."""

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from autohighlights_common.jobs import JobExit, counted, exit_job, exit_on_error, parse_job_arguments, require_env
from autohighlights_common.matches import Match, MatchFile, MatchFolder
from autohighlights_common.repository import MatchRepository
from autohighlights_common.tops import TopRepository, clip_prefix
from autohighlights_common.videos import VideoQueue, VideoStatus

FOLDER_ENV = {
    MatchFolder.REPLAYS: "REPLAYS_DIR",
    MatchFolder.RENDERS: "RENDERS_DIR",
    MatchFolder.EDITS: "EDITS_DIR",
    MatchFolder.THUMBNAILS: "THUMBNAILS_DIR",
}
GB = 1024**3


@dataclass(frozen=True)
class Leftovers:
    """Files that nothing needs any more, of a video with its matches, of one match or of a top."""

    # What the log calls their owner.
    owner: str
    files: list[MatchFile]
    # Records that they are gone, so they aren't taken again.
    forget: Callable[[], None]
    # What does the same by hand.
    by_hand: str


class EmptyFolder(Exception):
    """Files are recorded in a folder that was empty when the run started: most likely the wrong folder is mounted."""


@dataclass
class Cleanup:
    """The files deleted, with their size in bytes, and the files that were already gone."""

    deleted: dict[Path, int] = field(default_factory=dict)
    missing: list[Path] = field(default_factory=list)

    @property
    def freed(self) -> int:
        return sum(self.deleted.values())


def load_folders() -> dict[MatchFolder, Path]:
    """Each data folder, which must exist: deleting from a wrong folder would find nothing and still clean."""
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
    """Delete the files. Nothing is deleted if a name is not a bare file name, or if a file is in a folder that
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


@contextmanager
def uploaded_video(matches: MatchRepository) -> Iterator[Leftovers | None]:
    """The next uploaded video's files and its matches'."""
    with matches.claim_next_video(VideoQueue.CLEAN) as video:
        yield video and Leftovers(f"Video:    {video.label}", files_of(video.id, video.matches, matches),
                                  partial(matches.update_video_status, video.id, VideoStatus.CLEANED),
                                  "set it to 'cleaned'")


@contextmanager
def failed_video(matches: MatchRepository) -> Iterator[Leftovers | None]:
    """The next failed video's files and its matches'. The video stays failed, with its error."""
    with matches.claim_next_video(VideoQueue.CLEAN_FAILED) as video:
        yield video and Leftovers(f"Video:    {video.label} (failed)", files_of(video.id, video.matches, matches),
                                  partial(matches.forget_video_files, video.id),
                                  "delete its rows in video_files and those of its matches in match_files")


@contextmanager
def unused_match(matches: MatchRepository) -> Iterator[Leftovers | None]:
    """The files of the next match that no video uses. A failed one stays failed. One that waits for another video is
    downloaded again when it gets one."""
    with matches.claim_next_unused_with_files() as claim:
        if claim is None:
            yield None
            return
        match_id, match = claim
        yield Leftovers(f"Match:    {match.label} ({match.status})", matches.match_files(match_id),
                        partial(matches.forget_match_files, match_id), "delete its rows in match_files")


@contextmanager
def finished_top(tops: TopRepository, renders_dir: Path) -> Iterator[Leftovers | None]:
    """The files of the next top YouTube finished processing, or could not process. Its goals stay used."""
    with tops.claim_finished() as top:
        if top is None:
            yield None
            return
        # The clips the editor could not use are no longer recorded, but their files may still be there.
        clips = {*top.clips, *(path.name for path in renders_dir.glob(f"{clip_prefix(top.id)}*") if path.is_file())}
        yield Leftovers(f"Top:      {top.number}{' (failed)' if top.failed else ''}",
                        [*(MatchFile(MatchFolder.RENDERS, name) for name in sorted(clips)),
                         MatchFile(MatchFolder.EDITS, top.video), MatchFile(MatchFolder.THUMBNAILS, top.thumbnail)],
                        partial(tops.mark_cleaned, top.id), "set its cleaned_at in tops")


def files_of(video_id: int, video_matches: Iterable[Match], matches: MatchRepository) -> list[MatchFile]:
    return [*matches.video_files(video_id), *(file for match in video_matches for file in matches.match_files(match.id))]


def clean(claim_next: Callable[[], AbstractContextManager[Leftovers | None]], folders: Mapping[MatchFolder, Path],
          empty: Collection[MatchFolder]) -> list[Cleanup]:
    """Delete the files that `claim_next` gives, until it gives none."""
    cleanups = []
    while True:
        # Each one commits on its own. If deleting fails, it stays as it was and the next run tries again.
        with claim_next() as leftovers:
            if leftovers is None:
                return cleanups
            print(leftovers.owner)
            try:
                cleanup = delete_files(leftovers.files, folders, empty)
            except EmptyFolder as error:
                exit_job(JobExit.SETUP, f"Not cleaned: {error} If you deleted its files by hand, {leftovers.by_hand} "
                                        "yourself.")
            leftovers.forget()
        report(cleanup)
        cleanups.append(cleanup)


def report(cleanup: Cleanup) -> None:
    for path, size in cleanup.deleted.items():
        print(f"Deleted:  {path} ({size:,} bytes)")
    for path in cleanup.missing:
        print(f"Missing:  {path}")
    print(f"Freed:    {cleanup.freed / GB:.2f} GB")


def total(uploaded: Collection[Cleanup], failed: Collection[Cleanup], unused: Collection[Cleanup],
          tops: Collection[Cleanup]) -> str:
    """The run's last line: how many videos, matches and tops of each kind it cleaned, and the space it freed."""
    kinds = [(uploaded, "uploaded video", None), (failed, "failed video", None),
             (unused, "unused match", "unused matches"), (tops, "top", None)]
    cleaned = [counted(len(cleanups), noun, plural) for cleanups, noun, plural in kinds if cleanups]
    if not cleaned:
        return "Nothing to clean."
    freed = sum(cleanup.freed for cleanup in [*uploaded, *failed, *unused, *tops])
    return f"Cleaned:  {', '.join(cleaned)}. {freed / GB:.2f} GB freed"


def main() -> None:
    check = parse_job_arguments(__doc__).check
    folders = load_folders()

    if check:
        with exit_on_error():
            MatchRepository.check_connection()
        print("Ready:    the DB accepts the settings, and the four data folders are there.")
        return
    with exit_on_error(), MatchRepository.from_env() as matches, TopRepository.from_env() as tops:
        # Taken before deleting anything: this run's deletions can empty a folder.
        empty = empty_folders(folders)
        cleanups = [clean(claim_next, folders, empty)
                    for claim_next in (partial(uploaded_video, matches), partial(failed_video, matches),
                                       partial(unused_match, matches),
                                       partial(finished_top, tops, folders[MatchFolder.RENDERS]))]

    print(total(*cleanups))


if __name__ == "__main__":
    main()
