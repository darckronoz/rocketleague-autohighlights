# Cleaner

One-shot job that deletes the files of every `uploaded` match and marks each one `cleaned`, the last status a match reaches. The [uploader](../uploader/README.md) only sets a match to `uploaded` once YouTube has processed its video and has its thumbnail, so none of its files are needed anymore. It also deletes the files of every `failed` match, which stays `failed` with its error.

On each run it:

1. Notes which of the four data folders are empty, before it deletes anything.
2. Takes the oldest `uploaded` match and locks its row. Rows locked by another cleaner are skipped.
3. Reads the match's files from `match_files`. Each job records the files it saves there, as a data folder and a file name:

   | Folder | Files | Recorded by |
   |---|---|---|
   | `REPLAYS_HOST_DIR` | `<ballchasing_id>.replay` | [downloader](../downloader/README.md) |
   | `RENDERS_HOST_DIR` | `<ballchasing_id>.mp4`, `.boost.csv` and `.pov.csv` | [renderer](../renderer/README.md) |
   | `EDITS_HOST_DIR` | `<ballchasing_id>.mp4` | [editor](../editor/README.md) |
   | `THUMBNAILS_HOST_DIR` | `<ballchasing_id>.png` | [metadata job](../metadata/README.md) |

4. Deletes them, and prints each deleted file with its size. A file that is already gone is printed as `Missing:`, and the match is still cleaned.
5. Sets the match to `cleaned` and prints how much space it freed. Each match is committed on its own.
6. Goes back to step 2 until no `uploaded` match is left.
7. Does the same for each `failed` match that still has files in `match_files`, printed as `Match: <ballchasing_id> (failed)`. Instead of changing its status, it deletes the match's rows in `match_files`, so the match keeps its `failed` status and its `error`, and isn't taken again.
8. Prints the total, such as `Cleaned:  3 uploaded and 1 failed matches, 4.10 GB freed`.

If there is no `uploaded` match and no `failed` match with files, it prints `No uploaded or failed matches to clean.` and exits without error.

It deletes nothing else. It leaves alone the files of matches in any other status, `waiting_for_user` included, the `.partial` work folders, which their jobs clear themselves, and anything in the folders that `match_files` does not list.

## Failures

Each failure below stops the job with code 78 (setup, see [common's exit codes](../common/README.md#exit-codes)), so the [orchestrator](../orchestrator/README.md) stops its run.

- **A data folder doesn't exist**: the job stops before it reads the DB.
- **A match has files in a folder that was empty when the run started**: the job stops before deleting any of that match's files, and the match stays as it was. This usually means a `*_HOST_DIR` is wrong: Docker creates a missing host folder empty when it mounts it, and cleaning against it would mark the match cleaned while its files stay on disk. Fix the setting and run it again. If you deleted the match's files by hand, set an `uploaded` match to `cleaned`, or delete a `failed` match's rows in `match_files`, yourself.
- **A file can't be deleted, or a disk or DB error**: the job stops. The match being cleaned stays as it was, and the next run cleans it again. The files this run already deleted are then printed as `Missing:`.
- **The job is killed mid-run**: matches already cleaned stay cleaned. The one in progress stays as it was, and the next run finishes it.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `REPLAYS_HOST_DIR`, `RENDERS_HOST_DIR`, `EDITS_HOST_DIR` and `THUMBNAILS_HOST_DIR` must be the folders the other jobs use. They default to `data/replays`, `data/renders`, `data/edits` and `data/thumbnails` at the repo root.
2. Start the DB (see `db/README.md`). The cleaner joins its `autohighlights` network.

## Run

From the `cleaner` folder:

```bash
docker compose --env-file ../.env run --rm --build cleaner
```

The image installs the shared [`common`](../common/README.md) package. It mounts the four data folders read-write.

The [orchestrator](../orchestrator/README.md) runs it the same way, at the start and at the end of each run.

## Check

To check the setup without deleting anything, from the `cleaner` folder:

```bash
docker compose --env-file ../.env run --rm --build cleaner python clean_files.py --check
```

It makes sure the four data folders are set and mounted, and connects to the DB, then prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests delete files in temporary folders. From the `cleaner` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
