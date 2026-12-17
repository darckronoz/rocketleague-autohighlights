# DB

PostgreSQL database that tracks every replay and every video through the jobs. A video joins 2 to 4 matches of one player, so there are two main tables: `matches`, one row per replay, and `videos`.

## Matches

| `status` | Meaning |
|---|---|
| `pending` | Saved by the scraper, and no video uses it yet: its player has too few replays for a whole video |
| `ready` | A video uses it, and it waits for the downloader |
| `downloaded` | It waits for the renderer |
| `rendered` | The last one: from here on, its video's status says how far it got |
| `failed` | A job could not process it. The reason is in `error`, and its video lost it |

`video_id` is the video that uses the match. A `pending` or `failed` match has none, and the others always have one. So a replay with a `video_id` was used, and no other video takes it.

- The scraper stores what ballchasing lists about the replay: `duration_seconds`, `played_at`, `season`, `playlist`, its `pro_players`, its `download_url`, and `rocket_league_id`, the game's own ID. Two players can upload the same game as two replays, which share that ID, and only one of them is ever used. The matches from before 2026-12-16 have those details only if the scraper saw them again.
- The downloader stores the replay's stats from ballchasing in `replay_stats`: `overtime`, and `players` with each one's platform ID, team, goals, assists, saves, epic saves, shots, points, flip resets and demolitions.
- The renderer counts its failed attempts in `render_attempts`. It stores every player of the replay in `replay_players`, as `{name, team, pov}` with the name the game shows, for the editor's intro.

## Videos

| `status` | Meaning |
|---|---|
| `assembling` | Its matches are being downloaded and rendered, or they all are and it waits for the editor |
| `incomplete` | One of its matches failed. The [scraper](../scraper/README.md#a-video-that-lost-a-match) finds it another one, or lets its matches go |
| `waiting_for_user` | A render needs someone at the PC, and you chose Continue in the [orchestrator](../orchestrator/README.md#when-it-needs-you)'s pop-up, or nobody answered it in time. `error` says why it waits. It goes back to `assembling` once you say it can go on |
| `edited` | It waits for its title and thumbnail, for its upload, or for YouTube to process it |
| `uploaded` | YouTube processed it, so its files are not needed |
| `cleaned` | Its files are deleted |
| `failed` | It can't go on as a whole, such as when YouTube refuses it. The reason is in `error`, and its matches stay used |

- `player`: whose matches it has, as `{name, platform, platform_id}`.
- `warning`: a problem that didn't stop it, such as a thumbnail YouTube refused, so the video went out without it, or the LLM writing nothing usable, so its title came from the settings.
- `title` and `description`, from the metadata job. Their checks are YouTube's limits: a title is not blank and has at most 100 characters, a description has at most 5000 bytes, and neither contains `<` or `>`.
- `publish_at`: the slot the video goes public at. The uploader reserves it when the upload starts. It is unique, so a slot holds one video.
- `upload_session_uri`: the resumable upload in progress, so a killed run resumes it.
- `youtube_video_id`: set as soon as YouTube has the video, so it is never uploaded twice.
- `thumbnail_set`: set once YouTube also has the thumbnail. The video stays `edited` while YouTube processes it.

The videos from before 2026-12-16 have one match each.

## Files

`match_files` lists the files of each match (`replays` and `renders`), and `video_files` those of each video (`edits` and `thumbnails`), one row per file: the match's or video's ID, `folder` and `name`, the file's name in that folder. Each job finds the folder on its own machine, so the same row works for the renderer on Windows and for the jobs in Docker.

The [cleaner](../cleaner/README.md) deletes the files of each `uploaded` video and of its matches, and sets it to `cleaned`. Their rows stay, as a record of what each job saved. It also deletes the files of each `failed` video, and of each match that no video uses, with their rows, so they aren't cleaned again.

## Use a replay again

Once the cleaner has run, so no file is left behind. The scraper then takes the replays again when their player has enough for a video.

```sql
-- A failed match.
UPDATE matches SET status = 'pending', error = NULL, render_attempts = 0 WHERE id = <match>;

-- The matches of a failed video, which is deleted.
BEGIN;
UPDATE matches SET status = 'pending', video_id = NULL, render_attempts = 0 WHERE video_id = <video>;
DELETE FROM videos WHERE id = <video>;
COMMIT;
```

## Services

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

To add a status, write a migration that drops `matches_status_check` or `videos_status_check` and adds it again with the new value. Add the value to `MatchStatus` in `common/autohighlights_common/matches.py`, or to `VideoStatus` in `videos.py`, as well.

## psql

```bash
docker compose --env-file ../.env exec db psql -U autohighlights -d autohighlights
```
