"""The shorts' packages, ready to upload by hand, made with --shorts-only: the oldest rendered short, whatever became of
its video, gets its text for each platform and its package in <SHORTS_DIR>/ready/<short key>/.

The text is written and saved first, in a claim of its own, so a retry gives the same text. The package is then built
in a second claim of the same short: its text files are written next to its video in the folder the editor rendered it
to, which only the jobs use, and that folder is renamed to ready/<short key>/ in one step, on the same disk. Only then
is the short marked ready. A job stopped after the rename but before the DB leaves a package in ready/: the next run
checks it against the saved text and marks it ready. The video is never copied or encoded again.

A short that can't get its package through its own fault fails at the metadata stage, and the job goes on. A missing
video, a machine fault and a DB error leave it rendered: the job exits with the code that says what kind of error it
was. The orchestrator then passes that short's ID in SKIP_SHORTS, so the next run takes the one after it.
"""

import functools
import os
import time
from collections.abc import Collection
from pathlib import Path

from autohighlights_common.highlights import HighlightRepository, Short, ShortMedia, ShortState
from autohighlights_common.jobs import ORCHESTRATOR_HINT, JobExit, check_writable, exit_job, exit_on_error, require_env
from autohighlights_common.matches import pov_player, pov_shown_name, shown_name
from autohighlights_common.media import MediaError, exit_unless_match_fault, probe_details
from autohighlights_common.settings import MetadataJobSettings

from errors import MetadataFailed
from llm import ask
from package import FORMAT_VERSION, ShortPackage, build_package, package_files
from phrases import plain_name
from short_writer import AskShortLlm, ShortDraft, ShortFacts, write_short_text

# In SHORTS_DIR: the packages ready to upload, each in a folder named by its short's key.
READY_DIR_NAME = "ready"
# The IDs of the shorts to leave alone, separated by commas. Optional.
SKIP_ENV = "SKIP_SHORTS"


def run_shorts_only(settings: MetadataJobSettings, check: bool) -> None:
    """Give the oldest rendered short its text and package, or with `check`, check what that needs."""
    if not settings.shorts.enabled:
        exit_job(JobExit.SETUP, "--shorts-only makes only the shorts' packages, and shorts are off. Set "
                                "shorts.enabled = true in settings.toml.")
    shorts_dir = Path(require_env("SHORTS_DIR"))
    skip = shorts_to_skip()
    ask_llm = functools.partial(ask, require_env("LLM_URL"), settings.metadata.llm.model, answer=ShortDraft)
    with exit_on_error():
        if check:
            HighlightRepository.check_connection()
            check_writable(shorts_dir, "folders.shorts")
            print("Ready:     the DB accepts the settings, and folders.shorts can be written to.")
            return
        with HighlightRepository.from_env() as highlights:
            package_next(highlights, shorts_dir, settings, ask_llm, skip)


def shorts_to_skip() -> frozenset[int]:
    """The IDs in SKIP_SHORTS. Exits with JobExit.SETUP if it isn't a list of them."""
    value = os.getenv(SKIP_ENV, "").strip()
    try:
        return frozenset(int(short_id) for short_id in value.split(",")) if value else frozenset()
    except ValueError:
        exit_job(JobExit.SETUP, f"{SKIP_ENV} must be the IDs of shorts separated by commas, not {value!r}. "
                                f"{ORCHESTRATOR_HINT}")


def package_next(highlights: HighlightRepository, shorts_dir: Path, settings: MetadataJobSettings,
                 ask_llm: AskShortLlm, skip: Collection[int] = ()) -> None:
    """Give the oldest rendered short its text, unless an earlier run saved it, then its package. The shorts whose IDs
    are in `skip` are left alone."""
    with highlights.claim_next_short(ShortState.RENDERED, skip=skip) as short:
        if short is None:
            print("No rendered shorts waiting for their package.")
            return
        started = time.monotonic()
        print(f"Short:     {short.key}")
        if short.metadata is not None:
            print("Text:      saved by an earlier run")
        else:
            try:
                package = write_package(short, highlights, settings, ask_llm)
            except MetadataFailed as error:
                fail(highlights, short, str(error))
                return
            highlights.save_short_metadata(short.id, package.model_dump(mode="json"), FORMAT_VERSION)

    with highlights.claim_next_short(ShortState.RENDERED, short.id) as short:
        if short is None:
            print("Package:   another job took the short meanwhile")
            return
        ready = make_package(short, highlights, shorts_dir)
    if ready:
        print(f"Package:   {ready}")
    print(f"Took:      {time.monotonic() - started:.0f} s")


def write_package(short: Short, highlights: HighlightRepository, settings: MetadataJobSettings,
                  ask_llm: AskShortLlm) -> ShortPackage:
    """The short's document, with its text written. Raises MetadataFailed if it can't have one."""
    sources = highlights.short_sources(short.id)
    print(f"Match:     {sources.ballchasing_id}")
    listed_names = settings.scraper.listed_names
    if sources.player is not None:
        name = pov_shown_name(sources.player, sources.players, listed_names)
    elif (pov := pov_player(sources.players)) is not None:
        name = shown_name(pov.account, pov.name, listed_names)
    else:
        raise MetadataFailed("Its match has no POV player and is in no video, so its player's name is unknown.")
    if sources.playlist not in settings.metadata.kinds:
        raise MetadataFailed(f"Its match's playlist, {sources.playlist}, is not one of "
                             f"{', '.join(settings.metadata.kinds)}, so what its text can say is unknown.")
    facts = ShortFacts(plain_name(name), len(sources.plays), sources.playlist)
    print(f"Goals:     {facts.goals} of {facts.name}")
    text = write_short_text(facts, highlights.short_titles(), settings, ask_llm)
    print(f"Title:     {text.title}")
    if text.warning:
        print(f"Warning:   {text.warning}")
    return build_package(short, sources, facts, text, settings)


def make_package(short: Short, highlights: HighlightRepository, shorts_dir: Path) -> Path | None:
    """Build the package of the short, whose text is saved, in ready/, and mark it ready. Returns the package's
    folder, or None if the short failed."""
    files = package_files(ShortPackage.model_validate(short.metadata))
    video = shorts_dir / short.video_path
    rendered, ready = video.parent, shorts_dir / READY_DIR_NAME / short.key
    package_path = f"{READY_DIR_NAME}/{short.key}"

    if ready.exists():
        problem = package_problem(ready, video.name, files, short.media)
        if problem is None and rendered.exists():
            problem = f"{rendered} is there too"
        if problem:
            fail(highlights, short, f"{ready} is not the package of this short: {problem}.")
            return None
        highlights.mark_short_ready(short.id, package_path, f"{package_path}/{video.name}")
        print("Found:     the package of a stopped run, checked and kept")
        return ready

    if not video.is_file():
        exit_job(JobExit.SETUP, f"The short's video was not found: {video}. Check folders.shorts in settings.toml.")
    if problem := video_problem(video, short.media) or extra_files(rendered, [video.name, *files]):
        fail(highlights, short, f"{video} can't be packaged: {problem}.")
        return None
    for name, content in files.items():
        (rendered / name).write_bytes(content)
    ready.parent.mkdir(exist_ok=True)
    rendered.replace(ready)
    highlights.mark_short_ready(short.id, package_path, f"{package_path}/{video.name}")
    return ready


def video_problem(video: Path, media: ShortMedia) -> str | None:
    """What changed in the short's video since it was made and measured, or None if nothing did."""
    size = video.stat().st_size
    if size != media.size_bytes:
        return f"it is {size:,} bytes, not the {media.size_bytes:,} it had when it was made"
    try:
        stream = probe_details(video).video
    except MediaError as error:
        exit_unless_match_fault(error)
        return f"ffprobe can't read it: {error}"
    if (stream.width, stream.height) != (media.width, media.height):
        return f"it is {stream.width}x{stream.height}, not the {media.width}x{media.height} it was made at"
    return None


def extra_files(folder: Path, names: list[str]) -> str | None:
    """What else `folder` holds than the package's files, or None if nothing."""
    if others := sorted(path.name for path in folder.iterdir() if path.name not in names):
        return f"its folder also holds {', '.join(others)}"
    return None


def package_problem(ready: Path, video_name: str, files: dict[str, bytes], media: ShortMedia) -> str | None:
    """Why the folder in ready/ isn't the short's package, or None if it is: its video, of the size it was made at,
    and the text files the saved text gives, byte for byte, and nothing else."""
    names, expected = sorted(path.name for path in ready.iterdir()), sorted([video_name, *files])
    if names != expected:
        return f"it holds {', '.join(names) or 'nothing'}, not {', '.join(expected)}"
    if (size := (ready / video_name).stat().st_size) != media.size_bytes:
        return f"its {video_name} is {size:,} bytes, not {media.size_bytes:,}"
    if differ := [name for name, content in files.items() if (ready / name).read_bytes() != content]:
        return f"its {' and '.join(differ)} differ from the saved text"
    return None


def fail(highlights: HighlightRepository, short: Short, error: str) -> None:
    highlights.mark_metadata_failed(short.id, error)
    print(f"Warning:   the short failed: {error}")
