# Scraper

One-shot job that finds replays on ballchasing.com and registers them in the `matches` table. It does not download replay files; that is the Downloader's job.

On each run it:

1. Lists the **ranked doubles** replays from the **last 7 days** (by game date) with at least one **pro player**, newest first. It follows ballchasing's pagination when needed.
2. Skips replays that are already in `matches` (the `ballchasing_id` is unique).
3. Inserts the first `SCRAPE_COUNT` new ones (default 5) with status `ready`, each with its download URL (`https://ballchasing.com/api/replays/<id>/file`) and its pro players, and prints each one. It reads no further down ballchasing's list once it has them. Each pro player is stored with their name, platform and platform ID, team, whether they were MVP and whether their team won. The renderer uses these to find the pro in the replay and pick whose view to record.
4. Prints how many it registered, then exits.

Replays with a pro player that has no platform ID are skipped.

If the window has fewer than `SCRAPE_COUNT` new replays, it registers those and prints, for example, `Registered 2 of 5`. If every replay in the window is already tracked, it prints a message. Both exit without error.

`SCRAPE_COUNT` must be a whole number of 1 or more. Otherwise the job exits with code 78 (setup) before it reads ballchasing.

## Failures

The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)). The replays registered before the error stay registered.

- **75** (temporary): ballchasing or the network is down, a timeout, HTTP 429 or 5xx. The [orchestrator](../orchestrator/README.md) runs it again after a wait.
- **78** (setup): an invalid token or another HTTP error, a missing or invalid setting, a DB error.
- **1**: anything unexpected, such as a reply from ballchasing in a shape it doesn't know.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `SCRAPE_COUNT` sets how many new replays a run registers. It defaults to 5. The orchestrator sets it for each of its runs.
2. Start the DB (see `db/README.md`). The scraper joins its `autohighlights` network.

## Run

From the `scraper` folder:

```bash
docker compose --env-file ../.env run --rm --build scraper
```

The image installs the shared [`common`](../common/README.md) package.

The [orchestrator](../orchestrator/README.md) runs it the same way, after making sure the DB is up and cleaning up what earlier runs left. It sets `SCRAPE_COUNT` for each run to the new replays its batch needs, over the value in `.env`.

## Check

To check the setup without registering any replay, from the `scraper` folder:

```bash
docker compose --env-file ../.env run --rm --build scraper python scrape_replays.py --check
```

It connects to the DB and asks ballchasing whether it accepts `BALLCHASING_API_TOKEN`, then prints `Ready:`. It skips `SCRAPE_COUNT`, which the orchestrator sets for each run. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests register replays from a made-up ballchasing list into a fake `matches` table, so they need neither ballchasing nor the DB. From the `scraper` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
