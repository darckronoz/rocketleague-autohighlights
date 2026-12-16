# DB

PostgreSQL database that tracks every match and its status through the jobs (`ready` → `downloaded` → `rendered` → `edited` → `uploaded` → `cleaned`).

A match that a job cannot process is set to `failed`, and the reason goes in its `error` column.

A match whose render needs someone at the PC is set to `waiting_for_user` when you choose Continue in the [orchestrator](../orchestrator/README.md#when-it-needs-you)'s pop-up, or nobody answers it in time. `resume_status` keeps the status it goes back to once you say it can go on, and `error` says why it waits. `resume_status` is set only while a match waits.

`warning` holds a problem that didn't stop the match, such as a thumbnail YouTube refused, so its video went out without it, or the LLM writing nothing usable, so its title came from the settings.

The downloader stores the replay's stats from ballchasing in `replay_stats`: `overtime`, and `players` with each one's platform ID, team, goals, assists, saves, epic saves, shots, points, flip resets and demolitions. It is null for the matches downloaded before 2026-12-16.

The renderer counts its failed attempts in `render_attempts` and stores the pro whose view it recorded in `rendered_player`, shaped like a `pro_players` entry. It also stores every player of the replay in `replay_players`, as `{name, team, pov}` with the name the game shows, for the editor's intro.

The metadata job takes `edited` matches without a `video_title`, and writes the video's YouTube title and description in `video_title` and `video_description`. Their checks are YouTube's limits: a title is not blank and has at most 100 characters, a description has at most 5000 bytes, and neither contains `<` or `>`.

The uploader writes:

- `publish_at`: the slot the video goes public at. It is reserved when the upload starts and is unique, so a slot holds one video.
- `upload_session_uri`: the resumable upload in progress, so a killed run resumes it.
- `youtube_video_id`: set as soon as YouTube has the video, so it is never uploaded twice.
- `thumbnail_set`: set once YouTube also has the thumbnail. The match stays `edited` while YouTube processes the video, and the uploader sets it to `uploaded` once YouTube reports the video processed. From then on its files are not needed.

The `match_files` table lists the files the jobs saved for each match, one row per file: `match_id`, `folder` (`replays`, `renders`, `edits` or `thumbnails`) and `name`, the file's name in that folder. Each job finds the folder on its own machine, so the same row works for the renderer on Windows and for the jobs in Docker. The [cleaner](../cleaner/README.md) deletes the files of each `uploaded` match and sets it to `cleaned`. Their rows stay, as a record of what each job saved. It also deletes the files of each `failed` match, which keeps its status and `error`, and deletes those rows, so it isn't cleaned again.

- `db`: Postgres 19. Data lives in the `autohighlights-db_pgdata` volume, so it survives `down`/`up`. It is published on `127.0.0.1:${POSTGRES_HOST_PORT}`.
- `migrate`: [dbmate](https://github.com/amacneil/dbmate). It applies the pending SQL files in `migrations/` once the DB is healthy, then exits.

Other job projects reach the DB at host `db` on the `autohighlights` Docker network that this project creates.

## Setup

Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`).

## Run

From the `db` folder:

```bash
docker compose --env-file ../.env up -d     # start the DB and apply pending migrations
docker compose --env-file ../.env down      # stop it (data stays in the volume)
```

`--env-file` is needed because the `.env` file is shared with the other projects at the repo root.

## Migrations

To add a migration, create `migrations/<YYYYMMDDHHMMSS>_<name>.sql` with a `-- migrate:up` section and a `-- migrate:down` section. The next `up -d` applies it.

```bash
docker compose --env-file ../.env run --rm migrate status      # list applied and pending migrations
docker compose --env-file ../.env run --rm migrate rollback    # undo the latest migration
```

To add a status, write a migration that drops `matches_status_check` and adds it again with the new value. Add the value to `MatchStatus` in `common/autohighlights_common/matches.py` as well.

## psql

```bash
docker compose --env-file ../.env exec db psql -U autohighlights -d autohighlights
```
