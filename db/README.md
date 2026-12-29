# DB

PostgreSQL database that tracks every replay and every video through the jobs. A video joins 2 to 4 matches of one player, so there are two main tables: `matches`, one row per replay, and `videos`. The goals of each rendered match, and the short made of each match's, have tables of their own (see [Goals and shorts](#goals-and-shorts)), and so do the videos made of the best goals (see [Tops](#tops)).

## Matches

| `status` | Meaning |
|---|---|
| `pending` | Saved by the scraper, and no video uses it yet: its player has too few replays for a whole video |
| `ready` | A video uses it, and it waits for the downloader |
| `downloaded` | It waits for the renderer |
| `rendered` | The last one: from here on, its video's status says how far it got |
| `failed` | A job could not process it. The reason is in `error`, and its video lost it |

`video_id` is the video that uses the match. A `pending` or `failed` match has none, and the others always have one. So a replay with a `video_id` was used, and no other video takes it.

- The scraper stores what ballchasing lists about the replay: `duration_seconds`, `played_at`, `season`, `playlist`, its `pro_players`, its `download_url`, and `rocket_league_id`, the game's own ID. Two players can upload the same game as two replays, which share that ID, and only one of them is ever used. A tournament's referee can upload one game twice with two IDs: two replays with the same `player_accounts`, played closer together than the shorter one lasts, are one game too. The matches from before 2026-12-16 have those details only if the scraper saw them again.
  - `pro_players`: the players ballchasing tags as pro, and those of the scraper's list in `settings.toml`, as `{name, platform, platform_id, team, mvp, on_winning_team}`. The renderer follows the video's player among them.
  - `player_accounts`: every player's account as `platform:id`, sorted, by which the scraper tells that private matches are of one matchup, and that two replays with other `rocket_league_id`s are of one game. Null for the matches saved before 2026-12-22, which keep what they were saved with, and for a replay with a player ballchasing lists without a platform ID. A private match has 6: the scraper saves no other.
- The downloader stores the replay's stats from ballchasing in `replay_stats`: `overtime`, and `players` with each one's platform ID, team, goals, assists, saves, epic saves, shots, points, flip resets and demolitions.
- The renderer counts its failed attempts in `render_attempts`. It stores every player of the replay in `replay_players`, as `{name, team, pov}` with the name the game shows, for the editor's intro and boost HUD, which show the scraper's name for a listed player instead, and what it got of the replay's goals (see [Goals and shorts](#goals-and-shorts)).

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

## Goals and shorts

Each match of a video gets at most one short, 30 to 60 s, made of the goals the video's player scored in it. A video of 2 to 4 matches gives up to 4 shorts.

### Each match's goals

The renderer saves what it got of the goals in the transaction that marks the match `rendered` (see the [renderer's goal events](../renderer/README.md#goal-events)). On `matches`:
- `render_token`: the token of the render attempt, which marks the render's generation. A match rendered again gets a new one, so the goals of an earlier recording never apply to the new one.
- `events_version`: the version of the render's events file.
- `goal_capture_problem`: why its goals can't be trusted, such as a frames log that ends before the recording did.

| Capture | Columns | What the match gives the shorts |
|---|---|---|
| Complete | `render_token` set, no problem | Its goals: none in a 0-0 match |
| Problem | `render_token` and `goal_capture_problem` set | No goal is saved, so no short. The video's other matches still give theirs |
| Unavailable | All three null: rendered before 2026-12-21 | No short, and it is not a failure. Goals are never guessed from its POV log |

`replay_events` holds one row per goal of a complete capture: its `match_id`, the `render_token` of its render, `event_type` (`goal`), `event_order` from 1 in the order they were scored, and the replay `frame`.
- The scorer: `scorer_name` and `scorer_team` as the replay lists them, `scorer_match` (`resolved`, `ambiguous`, `not_found` or `uncertain_team`), and `scorer`, the replay player credited, only when resolved.
- `by_recorded_player`: the followed pro scored it. Only a resolved goal can be theirs.
- `time_status` (`ok`, `outside_span` or `unavailable`), `seconds_to_end`, when it shows in the render counted back from its end, only when `ok`, and `time_reason`, only when not.
- `points`, for the "Top 20 goals" videos, and where they come from: `shot_surface` (`ground`, `wall` or `air`), `shot_height` and `shot_resets`, at the scorer's last touch (see [how a goal was scored](../renderer/README.md#how-a-goal-was-scored)). All four are set, or none.
- `score_problem`: why a goal has no points. A goal saved before 2026-12-26 has neither: it was never scored.

A render's goals are saved once: `(match_id, render_token, event_type, event_order)` is unique, so a retry never adds a goal twice. The rows of earlier renders stay, because a finished short may use them, and the shorts only read those of the match's current `render_token`. The cleaner never deletes them: they stay for later highlights. A goal can feed a short and a top: only `top_goals` tells which ones a top used.

### Shorts

`shorts` holds one row per match (`match_id` is unique), saved once its plays are picked, even when it gives no short, so a rerun never picks another one. A short belongs to its match, and through it to the video the match is in: a match that leaves its video, as when it fails in the full edit or the scraper lets its video go, keeps its short, and one that joins another video later never gets a second one.

| `state` | Meaning |
|---|---|
| `pending_render` | Its plays are picked, and it waits to be rendered |
| `rendered` | Its file is made and checked, and it waits for its text and package |
| `ready` | Its package is ready, and it waits for its upload to YouTube. An upload that started has its `upload_session_uri` |
| `processing` | YouTube has it, and is processing it. Its package stays, for the other platforms |
| `uploaded` | YouTube processed it. It goes public at `publish_at` |
| `failed` | `failed_stage` (`render`, `metadata` or `upload`) and `error` say where and why. `attempts` counts the tries. A failed short isn't tried again |
| `skipped` | The match gives no short. `skip_reason` says why: `no_eligible_goals` (the video's player has no goal in it with a trustworthy time), `under_min_length` (their goals don't fill `shorts.min_seconds`, even with longer build-ups) or `no_trustworthy_goals` (its goal capture isn't complete) |

- `short_key`: names its folders in `folders.shorts`, as `v<video ID>-m<match ID>-<8 hex digits>`, with the video the match was in when its short was picked. The random part keeps it apart from the folders of a DB recreated since, whose IDs started over. It never holds the player's name.
- `layout`: how the gameplay fills the portrait frame, `blurred_background`. Null when skipped.
- `settings`: the `[shorts]` settings it was picked with, as `settings.toml` may change since.
- `video_path` and `package_path`: its file, and its package's folder, relative to `folders.shorts`, never with `..`. Once it is `ready`, its file is in its package: `ready/<short key>/short.mp4`.
- `width`, `height`, `fps`, `duration_seconds` (at most 60) and `size_bytes`: measured on its file, and required once it is `rendered`.
- `metadata` and `metadata_version`: its text for each platform, as its package's `metadata.json` holds it, and that format's version (see the [metadata job](../metadata/README.md#the-package)). Required once it is `ready`. The metadata job saves it once, while the short is `rendered`, and sets `ready`, or `failed` with `failed_stage = metadata`, only on a rendered short. It doesn't count `attempts`.
- `attempts` and `error`: the [editor](../editor/README.md#shorts) counts each try at rendering it. A try that hits a temporary error keeps its error while the short still waits, and the last try allowed by the short's `max_attempts` fails it. The editor sets `rendered` or `failed` only on a short that waits to be rendered.
- `publish_at`, `upload_session_uri`, `youtube_video_id` and `uploaded_at`: its upload, as for a video. The [uploader](../uploader/README.md#shorts) reserves the slot in `publish_at` when the upload starts, so no two shorts share one, and frees it if the upload fails. The shorts' slots are apart from the videos'. `uploaded_at`, which `videos` has too, is when YouTube got the whole file: the uploader counts both for its limit of uploads in 24 hours. It stays if YouTube then fails to process it.

To upload a short that failed at the `upload` stage again, once its cause is fixed and if it isn't on the channel: `UPDATE shorts SET state = 'ready', failed_stage = NULL, error = NULL, youtube_video_id = NULL WHERE id = <short>;`

`short_plays` lists each short's plays in `play_order`: the goal (`event_id`) and its `match_id`, which must be both the goal's and the short's, and where the play starts, scores and ends in that match's render, in seconds from its start.

A finished short is never changed by a render: a match rendered again gets new goals, under its new token, and the short's plays keep pointing at the old ones. A short that still waits to be rendered fails instead, as its plays' times are those of the earlier render.

## Tops

A top is a "Top 20 goals" video, made of the best goals of the videos already uploaded. `top.goals` in `settings.toml` sets how many it has, and `top.goals_to_pick_from` how many must wait before one is picked. The [orchestrator](../orchestrator/README.md#top-goals) makes it.

A goal is usable once it has points and YouTube has its video, with its thumbnail, even while it processes it. It must be of its match's current `render_token`, and in no top yet. A video that failed gives none. Once `top.goals_to_pick_from` goals are usable, the next top takes them all: the best ones get its places, and the rest are its replacements. No later top takes any of them, not even once their match is rendered again.

From the best goal to the worst:
1. The goals of the players in `scraper.players`, before anyone else's.
2. More `points`.
3. The more popular scorer: the first one in `scraper.players`.
4. The higher `shot_height`.
5. The most recent, by the match's `played_at`, then the last one scored in the match.

`tops` holds one row per top, and only one is unfinished at a time: the next one isn't picked until YouTube has it.
- `number`: its number in the series, from 1.
- `goal_count`: how many goals it has, as set when it was picked.
- `video`: the edited video's file name in `folders.edits`, or null until the [editor](../editor/README.md#tops) makes it.
- `title`, `description` and `thumbnail`: what the video goes to YouTube with, the last one as its file name in `folders.thumbnails`. The [metadata job](../metadata/README.md#tops) saves the three together. Null until then, and again once the top is edited again, as the description gives the time of each goal.
- `publish_at`, `upload_session_uri`, `youtube_video_id`, `thumbnail_set` and `warning`: its upload, as in `videos`. Its slot is one no video has. The [uploader](../uploader/README.md#tops) writes them.
- `uploaded_at`: when YouTube got it. Null while it is unfinished.
- `processed_at` or `error`: when YouTube finished processing it, or why it couldn't. A top with an error frees its slot, but its goals and its number stay used.
- `cleaned_at`: when the [cleaner](../cleaner/README.md) deleted its files.

`top_goals` holds every goal it took, with or without a place. The pick is saved once, so a retry never changes it.
- `popularity`: the scorer's position in `scraper.players` when the goal was picked, or null if they weren't in it.
- `drop_reason`: why the goal can't be used, such as its replay being gone. The next goal takes its place. With no replacement left, the top takes only as many as it needs of the best goals uploaded since, and waits if there are none.
- `render_attempts`: how many times the [renderer](../renderer/README.md#tops) failed to record it, plus how many times the editor could not use one of its clips. At `renderer.max_attempts`, the goal is dropped.
- `start_seconds`: when the goal starts in the edited video, or null if the video doesn't show it. An edit replaces them all. The description's [chapters](../metadata/README.md#chapters) come from them. A goal that takes the place of a dropped one has none, which tells the editor to make the video again.

`top_clips` holds the clips recorded of each goal, one per `view`: `player`, the scorer's, and `replay`, the slow motion.
- `video` and `boost`: their file names in `folders.renders`. Only the scorer's view has a boost log.
- `start_to_end`, `goal_to_end` and `stop_to_end`: where the clip starts, has its goal and stops, in seconds counted back from the end of the file.
- `hit_to_end`: when the scorer last hit the ball before the goal, counted the same way. Only in the scorer's view, and null if the game missed that hit, or if the clip was recorded before this was saved. The replay is planned from it.

Places aren't stored: the goals that weren't dropped take them in the order above.

To give up on the unfinished top, and make its goals usable again: `DELETE FROM tops WHERE uploaded_at IS NULL;`. The next one gets its number. Its clips stay in `folders.renders`: delete the files that start with `top<its ID>-` too, `top-<its ID>.mp4` in `folders.edits`, and `top-<its ID>.png` in `folders.thumbnails`.

## Files

`match_files` lists the files of each match (`replays` and `renders`), and `video_files` those of each video (`edits` and `thumbnails`), one row per file: the match's or video's ID, `folder` and `name`, the file's name in that folder. Each job finds the folder on its own machine, so the same row works for the renderer on Windows and for the jobs in Docker.

The [cleaner](../cleaner/README.md) deletes the files of each `uploaded` video and of its matches, and sets it to `cleaned`. Their rows stay, as a record of what each job saved, and so do the matches' goals in `replay_events`. The shorts' files are never recorded here, so the cleaner never deletes them. It also deletes the files of each `failed` video, and of each match that no video uses, with their rows, so they aren't cleaned again.

## Use a replay again

Once the cleaner has run, so no file is left behind. The scraper then takes the replays again when their player has enough for a video.

```sql
-- A failed match.
UPDATE matches SET status = 'pending', error = NULL, render_attempts = 0 WHERE id = <match>;

-- The matches of a failed video, which is deleted. Each match keeps its short, if it has one, so a match used again
-- never gets a second one.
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

To add a status, write a migration that drops `matches_status_check`, `videos_status_check` or `shorts_state_check` and adds it again with the new value. Add the value to `MatchStatus` in `common/autohighlights_common/matches.py`, `VideoStatus` in `videos.py` or `ShortState` in `highlights.py` as well.

## psql

```bash
docker compose --env-file ../.env exec db psql -U autohighlights -d autohighlights
```
