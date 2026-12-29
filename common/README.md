# Common

Python package (`autohighlights_common`) with the code that more than one job needs:

- `matches`: what the `matches` table holds: `MatchStatus`, `Player` and `ProPlayer` (an entry of the `pro_players` JSONB column), `MatchPlayer` (an entry of `replay_players`), `MatchStats` and `PlayerStats` (the `replay_stats` JSONB column), `Replay` (a replay as ballchasing lists it), `SavedReplay` (one that no video uses yet), `Eligibility` (which saved replays a new video may use, from the scraper's settings), `Match` (one a job takes, with its video's player), `MatchProgress` (what the jobs have written about it), `MatchFolder` and `MatchFile` (a file a job saved, as a data folder and a file name). `pov_player_name` is the name of the player a replay was recorded from, among its players. `shown_name` and `pov_shown_name` are the names the channel's texts give a player: the one the scraper's list gives their account, else the one the game shows. `shown_players` is a match's players with those names. `Player.account_id` is an account as `platform:id`, as ballchasing filters replays by it and `player_accounts` stores it, and `PRIVATE_PLAYLIST` and `PRIVATE_TEAM_SIZE` are what a private match is, and `PLAYLISTS` the only playlists the jobs take.
- `videos`: the same for the `videos` table: `VideoStatus`, `Video` with its matches in playing order, `VideoQueue` (what a video waits for), `IncompleteVideo`, `WaitingVideo`, `PendingUpload`, `ProcessingUpload` and `VideoProgress`. `best_first` is the order the matches play in: the ones the player won first, then by their points, then by their goals. The editor and the metadata job both get the matches in that order, so they agree on which one is first.
- `database`: `Database`, the connection both repositories open, with the settings from the environment (`from_env`) and `check_connection`, which only connects, for a job's [check](#check).
- `repository`: `MatchRepository`, every query on those tables.
  - The scraper saves replays through it (`save_replay`), reads and counts those no video uses that its `Eligibility` lets a new video use (`unused_replays`, `count_unused_replays`), reads when each player last got a video (`last_videos`), makes videos of them (`create_video`), and repairs the videos that lost a match (`incomplete_videos`, `repair_video`, `release_video`).
  - The jobs claim what they work on through it, with its row locked until they end: `claim_next` for a match, `claim_next_video` for a video, with the matches of the oldest video first. They store what they add, including the files they save (`add_match_files`, `add_video_files`). The renderer's `mark_rendered` also saves what it got of the replay's goals (see `highlights`). `mark_match_failed` also takes the match out of its video, which becomes `incomplete`.
  - The orchestrator reads through it what a job takes next (`next_match`, `next_video`), how many wait for each job (`count_matches`, `count_videos`), the videos in progress (`videos_in_progress`) and how far each one got (`match_progress`, `video_progress`). It also sets aside a video whose render needs you (`wait_for_user`), lists those (`waiting_for_user`) and puts them back in line (`resume_waiting`).
  - `check_connection` only connects, for a job's [check](#check).
- `highlights`: the goals of each rendered match and the shorts made of them, as the `replay_events`, `shorts` and `short_plays` tables store them (see the [DB](../db/README.md#goals-and-shorts)).
  - `ReplayPlayer`, `ScorerMatch` and `FrameTimeStatus`, which the renderer and the DB share. `ReplayPlayer.has_account` tells whether they are the account ballchasing names. `ReplayEvent` is a goal of a render, and `GoalCapture` what the renderer got of them: the render's token, which marks its generation, the events file's version, and the goals or the problem that makes them untrustworthy.
  - `save_capture` saves a capture in the transaction that marks the match rendered. If the DB refuses the goals, none is saved, and the capture is saved with the problem, so the render goes on.
  - `HighlightRepository`: `match_goals` gives what a match gives the shorts (`MatchGoals`: complete, with the goals of its current render, a problem, or unavailable). `save_pick` saves the plays picked for a match's short, or why it gives none, once: a rerun gets back the short already saved. It refuses a match in no video, and the DB refuses a play of another match's goal. `short_of` reads a match's short, and `claim_next_short` locks the next one in a state as `claim_next` does with a match. `rendered_again` tells whether a short's match was rendered again since the pick. The editor records how a short's render went: `mark_short_rendered` with what it measured on the file (`ShortMedia`), `mark_render_failed`, and `record_render_retry` for a temporary error. Each counts the try, and refuses a short that doesn't wait to be rendered.
  - The metadata job packages a rendered short through it. A `Short` reads back its file (`video_path`, `media`) and its text (`metadata`). `claim_next_short` also takes one given short. `short_sources` tells where a short comes from, even once its match left its video (`ShortSources`: its match's ballchasing ID and players, a `SourcePlay` per play with its goal's order and frame, and the video the match is in now with its player, or none). `short_titles` lists the shorts' titles so far. `save_short_metadata` saves a rendered short's text once, and `mark_short_ready` and `mark_metadata_failed` change only a rendered short, the first only once its text is saved.
  - The orchestrator and its page follow the shorts through it. `next_short` and `count_shorts` tell which short the job of a `ShortQueue` takes next and how many wait, without locking them, and without those to skip: `PACKAGE` for the metadata job, `UPLOAD` for the uploader. `short_progress` tells how far one got (`ShortProgress`), and `last_short_id` and `shorts_after` which ones a run picked. `short_counts` counts them all by state, skip reason and failed stage (`ShortCounts`). It tells the ones that wait for the editor from the blocked ones, whose video no longer goes through it. `packaged_shorts` lists the last ones with a package, on YouTube or not (`PackagedShort`).
  - The uploader follows each short's upload through it, with the same methods as `MatchRepository` has for the videos: `next_upload` (a `PendingShortUpload`), `taken_slots`, `start_upload`, `reset_upload`, `set_youtube_video`, `processing_uploads` (a `ProcessingShort` each), `mark_uploaded` and `mark_upload_failed`. Each one changes only a short in the state it is for. `MatchRepository.recent_uploads` lists when YouTube got each video and short since a time.
  - It imports the settings only for their type, so the cleaner and the downloader, which have no pydantic, can use the repository.
- `tops`: the "Top 20 goals" videos, as the `tops` and `top_goals` tables store them (see the [DB](../db/README.md#tops)). `best_goals_first` is the order of the goals, and `popularity_of` finds a goal's scorer in the scraper's list, by their account. In `TopRepository`, `count_usable_goals` tells how many goals wait for a top, `progress` what the top to work on needs next (a `TopStep`), and `next_top` gives the top to make now, or none if none is due: it picks one, or gives back the unfinished one, filled if it lacks goals. A `Top` that isn't `complete` has to wait for more. `drop_goal` takes out a goal that can't be used, `drop_match_goals` every one of a match, `set_metadata` saves its title, description and thumbnail, which `mark_edited` clears. The [uploader](../uploader/README.md#tops) follows its upload with the same methods as `MatchRepository` has for the videos, and `set_youtube_video` lets the next top be picked. The [cleaner](../cleaner/README.md) takes the ones YouTube is done with from `claim_finished`. The [renderer](../renderer/README.md#tops) saves a goal's clips with `save_clip`, as a `TopClip` for each `ClipView`, reads them with `clips`, and counts its failed tries with `add_render_attempt`. The [editor](../editor/README.md#tops) reads the top with `unfinished_top`, saves its video and when each goal starts with `mark_edited`, and has a clip it can't use recorded again with `forget_clip`. `scorer_view` gives the players of a goal's match the names the channel shows, with the scorer as the POV, and `scorer_name` gives the scorer's.
- `ballchasing`: an authenticated ballchasing.com API session, `ping`, which checks that ballchasing can be reached and accepts the token, `download_file`, which saves a replay, and `gone`, which tells whether a failed download means that the replay no longer exists.
- `settings`: the jobs' settings, one pydantic model per section of `settings.toml`, such as `EditorSettings`, with the rules each setting must follow. Each job has a model of the sections it reads, such as `EditorJobSettings` (`[channel]`, `[scraper]`, `[editor]` and `[shorts]`), and reads them with `from_env()`. The orchestrator checks `settings.toml` with the same models and passes each job its sections as JSON in a variable, such as `EDITOR_SETTINGS`, so a setting is checked the same way on both sides. `ScraperSettings` also gives its list of players as `Player`s (`listed_players`), the name it gives each account (`listed_names`), `since` as a time (`since_time`), and the `Eligibility` of its replays. A job run without them, or with an invalid one, exits with code 78 and says to run it through the orchestrator. There are no defaults here: `settings.example.toml` at the repo root holds them (see the [orchestrator's settings](../orchestrator/README.md#settings)). It also has what both the settings' rules and the jobs need: `utf16_length` counts a text as TikTok and Windows do, an emoji as 2, and `short_description` and `short_caption` build a short's text for each platform, within `MAX_CAPTION_LENGTH` and `MAX_SHORT_HASHTAGS`.
- `jobs`: `JobExit`, `exit_job`, `require_env`, `exit_on_error`, `parse_job_arguments`, `parse_count`, `counted`, `check_writable`, `shorts_to_skip` and `use_published_db` for the job entry points and the orchestrator. `JobExit` lists the exit codes a job uses when it exits without changing its match or video, so the orchestrator knows what to do (see [Exit codes](#exit-codes)), and `exit_job` prints a message and exits with one of them. `exit_on_error` turns the usual failures (ballchasing, the DB, files) into a message and the right exit code: when ballchasing refuses the token, the message says to check `BALLCHASING_API_TOKEN`. `parse_job_arguments` reads a job's command line, where `--check` asks the job to check what it needs and exit without taking a match (see [Check](#check)), and, for a job that makes shorts, `--shorts-only`. `parse_count` checks a count, such as `SCRAPE_COUNT` or `--videos`. `counted` writes a count with its noun, such as `1 video` or `2 matches`. `check_writable` exits with code 78 unless the job can write to a folder, such as `folders.shorts`. `use_published_db` points a program that runs on the host, such as the renderer, at the DB's published port, `127.0.0.1:${POSTGRES_HOST_PORT}`.
- `testing`: `example_settings`, a job's settings with the values of `settings.example.toml`, for the jobs' tests.
- `media`: `probe` and `run` for ffprobe and ffmpeg, which must be on the PATH, and `MediaError` when they fail or ffprobe's output can't be read. `probe_details` reads more of a file than `probe`, to check one that was made: its picture's codec, pixel format, size and frame rates, its sound's codec and sample rate, when each starts and how long it lasts, and the file's length and size. `machine_fault` tells a video at fault from a machine at fault: if ffmpeg was stopped by a signal (such as when memory runs out) it says `TEMPORARY`, and if the disk is full `SETUP`. `exit_unless_match_fault` exits with that code, so the job doesn't fail the match or the video for it.

Its dependencies are version ranges. Each job pins exact versions in its own `requirements.txt`.

## Use it in a job

The job's `compose.yml` passes this folder as an extra build context named `common`:

```yaml
build:
  context: .
  additional_contexts:
    common: ../common
```

The job's `Dockerfile` installs it from that context, without copying it into the image:

```dockerfile
COPY requirements.txt .
RUN --mount=type=bind,from=common,target=/tmp/common,rw \
    pip install --no-cache-dir -r requirements.txt /tmp/common
```

Outside Docker, install it in the job's virtual environment with `pip install -e ../common`.

## Check

Each job takes `--check`. It then reads its settings, connects to the DB and reaches the services it uses, as a run does before it takes a match, and exits without taking one: with 0 and a line that starts with `Ready:`, or with the exit code and the message of the first problem it finds, as a run would (see [Exit codes](#exit-codes)). The orchestrator runs every job's check before a run starts (see [its README](../orchestrator/README.md#ready-to-run)). Each job's README says what its check covers.

## Exit codes

A job that fails without changing its match or video exits with one of these codes, from `JobExit`. The orchestrator acts on them (see [its README](../orchestrator/README.md#failures)). A job that changes it, for example by setting it to `failed`, still exits with 1: the orchestrator reads it in the DB instead.

| Code | `JobExit` | Meaning |
|---|---|---|
| 75 | `TEMPORARY` | It may work if tried again later: a network error, a timeout, HTTP 429 or 5xx, a browser or ffmpeg that crashed. |
| 76 | `YOUTUBE_LIMIT` | YouTube's daily API quota is used up, the channel reached its upload or thumbnail limit, or the uploader reached `uploader.max_uploads_in_24_hours`. |
| 78 | `SETUP` | A setting, a file, a token, the sign-in, the DB or a full disk: the next match would fail the same way. |
| 79 | `NEEDS_USER` | The renderer needs someone at the PC: the game lost focus, or Rocket League, BakkesMod or OBS is not ready. |

Any other non-zero code, such as 1 for an uncaught exception, is an unexpected error. `docker compose run` exits with its container's exit code, so the codes reach the orchestrator through it.

## Tests

From the `common` folder, with any job's virtual environment that has `pytest` and this package installed, such as the orchestrator's:

```bash
python -m pytest
```

The tests of `repository`, which cover `highlights` too, and of `TopRepository` need a real Postgres, and are skipped without one. Run them after changing a query or a migration. They make a database of their own from the migrations in `db/migrations`, and drop it at the end, so any server does. A throwaway one:

```bash
docker run --rm -d --name autohighlights-test-db -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:19
REPOSITORY_TEST_DSN="host=127.0.0.1 port=55432 user=postgres password=test" python -m pytest
docker stop autohighlights-test-db
```
