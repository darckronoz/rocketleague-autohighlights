# Common

Python package (`autohighlights_common`) with the code that more than one job needs:

- `matches`: the `matches` and `match_files` tables: `MatchStatus`, `ProPlayer` (an entry of the `pro_players` JSONB column), `MatchPlayer` (an entry of `replay_players`), `MatchStats` and `PlayerStats` (the `replay_stats` JSONB column), `PendingUpload` (an edited match the uploader takes), `ProcessingUpload` (an edited match whose video YouTube is processing), `MatchProgress` (what the jobs have written about a match, which the orchestrator compares before and after each job's run), `MatchFolder` and `MatchFile` (a file a job saved for a match, as a data folder and a file name) and `MatchRepository`, which jobs claim matches through (`check_connection` only connects, for a job's [check](#check)), and which stores what each job adds to a match, including the files it saves (`add_files`). The orchestrator reads through it which match a job takes next (`next_match`, `next_upload`), how many wait for each job (`count_waiting`, `count_uploads`) and how far a match got (`progress`). It also sets aside a match whose render needs you (`wait_for_user`), lists those (`waiting_for_user`, as `WaitingMatch`) and puts them back in line (`resume_waiting`).
- `ballchasing`: an authenticated ballchasing.com API session, and `ping`, which checks that ballchasing can be reached and accepts the token.
- `settings`: the jobs' settings, one pydantic model per section of `settings.toml`, such as `EditorSettings`, with the rules each setting must follow. Each job has a model of the sections it reads, such as `EditorJobSettings` (`[channel]` and `[editor]`), and reads them with `from_env()`. The orchestrator checks `settings.toml` with the same models and passes each job its sections as JSON in a variable, such as `EDITOR_SETTINGS`, so a setting is checked the same way on both sides. A job run without them, or with an invalid one, exits with code 78 and says to run it through the orchestrator. There are no defaults here: `settings.example.toml` at the repo root holds them (see the [orchestrator's settings](../orchestrator/README.md#settings)).
- `jobs`: `JobExit`, `exit_job`, `require_env`, `exit_on_error`, `parse_job_arguments`, `parse_count`, `counted` and `use_published_db` for the job entry points and the orchestrator. `JobExit` lists the exit codes a job uses when it exits without changing its match, so the orchestrator knows what to do (see [Exit codes](#exit-codes)), and `exit_job` prints a message and exits with one of them. `exit_on_error` turns the usual failures (ballchasing, the DB, files) into a message and the right exit code: when ballchasing refuses the token, the message says to check `BALLCHASING_API_TOKEN`. `parse_job_arguments` reads a job's command line, where `--check` asks the job to check what it needs and exit without taking a match (see [Check](#check)). `parse_count` checks a count, such as `SCRAPE_COUNT` or `--videos`. `counted` writes a count with its noun, such as `1 video` or `2 videos`. `use_published_db` points a program that runs on the host, such as the renderer, at the DB's published port, `127.0.0.1:${POSTGRES_HOST_PORT}`.
- `testing`: `example_settings`, a job's settings with the values of `settings.example.toml`, for the jobs' tests.
- `media`: `probe` and `run` for ffprobe and ffmpeg, which must be on the PATH, and `MediaError` when they fail or ffprobe's output can't be read. `exit_unless_match_fault` tells a video at fault from a machine at fault: if ffmpeg was stopped by a signal (such as when memory runs out) it exits with `TEMPORARY`, and if the disk is full with `SETUP`, so the job doesn't fail the match for it.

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

A job that fails without changing its match exits with one of these codes, from `JobExit`. The orchestrator acts on them (see [its README](../orchestrator/README.md#failures)). A job that changes its match, for example by setting it to `failed`, still exits with 1: the orchestrator reads the match in the DB instead.

| Code | `JobExit` | Meaning |
|---|---|---|
| 75 | `TEMPORARY` | It may work if tried again later: a network error, a timeout, HTTP 429 or 5xx, a browser or ffmpeg that crashed. |
| 76 | `YOUTUBE_LIMIT` | YouTube's daily API quota is used up, or the channel reached its upload or thumbnail limit. |
| 78 | `SETUP` | A setting, a file, a token, the sign-in, the DB or a full disk: the next match would fail the same way. |
| 79 | `NEEDS_USER` | The renderer needs someone at the PC: the game lost focus, or Rocket League, BakkesMod or OBS is not ready. |

Any other non-zero code, such as 1 for an uncaught exception, is an unexpected error. `docker compose run` exits with its container's exit code, so the codes reach the orchestrator through it.

## Tests

From the `common` folder, with any job's virtual environment that has `pytest` and this package installed, such as the orchestrator's:

```bash
python -m pytest
```
