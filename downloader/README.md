# Downloader

One-shot job that downloads the replay file of one `ready` match and its players' stats, and marks the match `downloaded`. A match is only `ready` once the [scraper](../scraper/README.md) made a video of it, so nothing is downloaded for a player without enough replays for a whole video.

On each run it:

1. Takes the next match with status `ready`, from the oldest video first, and locks its row until the run ends. Rows locked by another downloader are skipped, so several downloaders can run at the same time.
2. Asks ballchasing for the replay's stats: each player's goals, assists, saves and so on. They decide which match of the video goes first, and the [metadata job](../metadata/README.md#the-title-and-description) writes the title and description from them.
3. Downloads `download_url` with the ballchasing API token into `<ballchasing_id>.replay.part`, then renames it to `<ballchasing_id>.replay`. A `.replay` file is always complete.
4. Records the replay in `match_files`, for the [cleaner](../cleaner/README.md), stores the stats in `replay_stats` and sets the match to `downloaded`, then exits.

If there is no `ready` match, it prints a message and exits without error.

## Failures

- **The replay is gone from ballchasing** (HTTP 404 or 410): the match is set to `failed`, with the reason in its `error` column, and the job exits with code 1. That match is not tried again. Its video becomes `incomplete`, and the scraper finds it [another match](../scraper/README.md#a-video-that-lost-a-match).
- **Anything else**: nothing is written to the DB, so the match stays `ready`. No partial file is left behind. The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): ballchasing or the network is down, a timeout, HTTP 429 or 5xx. The [orchestrator](../orchestrator/README.md) tries again after a wait.
  - **78** (setup): an invalid token or another HTTP error, a missing setting, a disk or DB error.
- **The job is killed mid-download**: the DB rolls the claim back, so the match stays `ready`. The next run overwrites any leftover `.part` file.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `folders.replays` in `settings.toml` sets where the replays go on the host: `data/replays` at the repo root in the example, which is ignored by git.
2. The orchestrator starts the DB (see `db/README.md`) before it runs the downloader, which joins its `autohighlights` network.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job downloader
```

The image installs the shared [`common`](../common/README.md) package.

The [orchestrator](../orchestrator/README.md) runs it once per match of its batch's videos, and passes it the replays folder. It refuses to run without it.

## Check

To check the setup without downloading anything, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job downloader --check
```

It creates the replays folder if it is missing, connects to the DB and asks ballchasing whether it accepts `BALLCHASING_API_TOKEN`, then prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests read the stats from made-up ballchasing answers, so they need neither ballchasing nor the DB. From the `downloader` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
