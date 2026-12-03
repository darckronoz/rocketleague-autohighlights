# Scraper

One-shot job that finds replays on ballchasing.com and registers them in the `matches` table. It does not download replay files; that is the Downloader's job.

On each run it:

1. Lists the **ranked doubles** replays from the **last 7 days** (by game date) with at least one **pro player**, newest first. It follows ballchasing's pagination when needed.
2. Skips replays that are already in `matches` (the `ballchasing_id` is unique).
3. Inserts the first new one with status `ready`, its download URL (`https://ballchasing.com/api/replays/<id>/file`) and its pro players, then exits. Each pro player is stored with their name, platform and platform ID, team, whether they were MVP and whether their team won. The renderer uses these to find the pro in the replay and pick whose view to record.

Replays with a pro player that has no platform ID are skipped.

Each run registers at most one replay. If every replay in the window is already tracked, it prints a message and exits without error.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`).
2. Start the DB (see `db/README.md`). The scraper joins its `autohighlights` network.

## Run

From the `scraper` folder:

```bash
docker compose --env-file ../.env run --rm --build scraper
```

The image installs the shared [`common`](../common/README.md) package.
