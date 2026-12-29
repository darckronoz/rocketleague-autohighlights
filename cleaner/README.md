# Cleaner

One-shot job that deletes the files nothing needs any more:

- of every `uploaded` video and its matches. It marks the video `cleaned`, the last status a video reaches. The [uploader](../uploader/README.md) only sets a video to `uploaded` once YouTube has processed it and has its thumbnail.
- of every `failed` video and its matches. The video stays `failed`, with its error.
- of every match that no video uses: a `failed` one, which keeps its error, or a `pending` one whose video let it go. If another video takes that one, it is downloaded and rendered again.
- of every "Top 20 goals" that YouTube finished processing, or could not process: its clips and their boost logs, its video and its thumbnail (see the [DB](../db/README.md#tops)). Its goals stay used.

On each run it:

1. Notes which of the four data folders are empty, before it deletes anything.
2. Takes the oldest `uploaded` video and locks its row. Rows locked by another cleaner are skipped.
3. Reads the video's files from `video_files` and its matches' from `match_files`. Each job records the files it saves there, as a data folder and a file name:

   | Folder | Files | Table | Recorded by |
   |---|---|---|---|
   | `folders.replays` | `<ballchasing_id>.replay` | `match_files` | [downloader](../downloader/README.md) |
   | `folders.renders` | `<ballchasing_id>.mp4`, `.boost.csv`, `.pov.csv` and `.events.json` | `match_files` | [renderer](../renderer/README.md) |
   | `folders.edits` | `<video id>.mp4` | `video_files` | [editor](../editor/README.md) |
   | `folders.thumbnails` | `<video id>.png` | `video_files` | [metadata job](../metadata/README.md) |

   The edits and thumbnails from before 2026-12-16 are named after their match.

4. Deletes them, and prints each deleted file with its size. A file that is already gone is printed as `Missing:`, and the video is still cleaned.
5. Sets the video to `cleaned` and prints how much space it freed. Each video is committed on its own.
6. Goes back to step 2 until no `uploaded` video is left.
7. Does the same for each `failed` video, then for each match that no video uses, if they still have files recorded. Instead of changing their status, it deletes those rows, so they aren't taken again.
8. Does the same for each top YouTube is done with, and sets its `cleaned_at`. Its clips are those in `top_clips`, of dropped goals too, and any other file in `folders.renders` that starts with `top<top ID>-`, such as a clip the editor could not use.
9. Prints the total, such as `Cleaned:  3 uploaded videos, 1 failed video, 2 unused matches, 1 top. 5.50 GB freed`.

If there is nothing to clean, it prints `Nothing to clean.` and exits without error.

It deletes nothing else. It leaves alone the files of every other video, `incomplete` and `waiting_for_user` included, the `.partial` work folders, which their jobs clear themselves, and, but for the clips of a finished top, anything in the folders that the DB does not list.

## Failures

Each failure below stops the job with code 78 (setup, see [common's exit codes](../common/README.md#exit-codes)), so the [orchestrator](../orchestrator/README.md) stops its run.

- **A data folder doesn't exist**: the job stops before it reads the DB.
- **A file is recorded in a folder that was empty when the run started**: the job stops before deleting any file of that video or match, which stays as it was. This usually means a folder in `[folders]` in `settings.toml` is wrong: Docker creates a missing host folder empty when it mounts it, and cleaning against it would mark the video cleaned while its files stay on disk. Fix the setting and run it again. If you deleted the files by hand, the message says what to change in the DB.
- **A file can't be deleted, or a disk or DB error**: the job stops. The video or match being cleaned stays as it was, and the next run cleans it again. The files this run already deleted are then printed as `Missing:`.
- **The job is killed mid-run**: what it already cleaned stays cleaned. The one in progress stays as it was, and the next run finishes it.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). It cleans the folders of `[folders]` in `settings.toml`, which the other jobs use too.
2. The orchestrator starts the DB (see `db/README.md`) before it runs the cleaner, which joins its `autohighlights` network.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job cleaner
```

The image installs the shared [`common`](../common/README.md) package. It mounts the four data folders read-write.

The [orchestrator](../orchestrator/README.md) runs it at the start of each run and after each batch, and passes it the folders. It refuses to run without them.

## Check

To check the setup without deleting anything, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job cleaner --check
```

It makes sure the four data folders are set and mounted, and connects to the DB, then prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests delete files in temporary folders. From the `cleaner` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
