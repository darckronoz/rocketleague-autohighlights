# Scraper

One-shot job that finds replays on ballchasing.com and registers them in the `matches` table. It does not download replay files; that is the Downloader's job.

On each run it:

1. Lists the replays of `playlist` from the last `days_back` days (by game date) with at least one **pro player**, newest first: `ranked-doubles` and 7 in the example. Both are in `[scraper]` in `settings.toml`. It follows ballchasing's pagination when needed.
2. Skips replays that are already in `matches` (the `ballchasing_id` is unique).
3. Inserts as many new ones as the orchestrator asks for with status `ready`, each with its download URL (`https://ballchasing.com/api/replays/<id>/file`) and its pro players, and prints each one. It reads no further down ballchasing's list once it has them. Each pro player is stored with their name, platform and platform ID, team, whether they were MVP and whether their team won. The renderer uses these to find the pro in the replay and pick whose view to record.
4. Prints how many it registered, then exits.

Replays with a pro player that has no platform ID are skipped.

If the window has fewer new replays than asked for, it registers those and prints, for example, `Registered 2 of 5`. If every replay in the window is already tracked, it prints a message. Both exit without error.

The count, `SCRAPE_COUNT`, must be a whole number of 1 or more. Otherwise the job exits with code 78 (setup) before it reads ballchasing. The [orchestrator](../orchestrator/README.md) sets it for each run, with the job's settings, and the job refuses to run without them.

## Failures

The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)). The replays registered before the error stay registered.

- **75** (temporary): ballchasing or the network is down, a timeout, HTTP 429 or 5xx. The [orchestrator](../orchestrator/README.md) runs it again after a wait.
- **78** (setup): an invalid token or another HTTP error, a missing or invalid setting, a DB error.
- **1**: anything unexpected, such as a reply from ballchasing in a shape it doesn't know.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`), and `[scraper]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)).
2. The orchestrator starts the DB (see `db/README.md`) before it runs the scraper, which joins its `autohighlights` network.

## Run

The [orchestrator](../orchestrator/README.md) runs it, after making sure the DB is up and cleaning up what earlier runs left, and asks it for the new replays its batch needs. To run it by itself, from the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job scraper --count 5
```

The image installs the shared [`common`](../common/README.md) package.

## Check

To check the setup without registering any replay, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job scraper --check
```

It reads its settings, connects to the DB and asks ballchasing whether it accepts `BALLCHASING_API_TOKEN`, then prints `Ready:`. It needs no count. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests register replays from a made-up ballchasing list into a fake `matches` table, so they need neither ballchasing nor the DB. From the `scraper` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
