# Common

Python package (`autohighlights_common`) with the code that more than one job needs:

- `matches`: the `matches` and `match_files` tables: `MatchStatus`, `ProPlayer` (an entry of the `pro_players` JSONB column), `MatchPlayer` (an entry of `replay_players`), `PendingUpload` (an edited match the uploader takes), `ProcessingUpload` (an edited match whose video YouTube is processing), `MatchProgress` (what the jobs have written about a match, which the orchestrator compares before and after each job's run), `MatchFolder` and `MatchFile` (a file a job saved for a match, as a data folder and a file name) and `MatchRepository`, which jobs claim matches through, and which stores what each job adds to a match, including the files it saves (`add_files`). The orchestrator reads through it which match a job takes next (`next_match`, `next_upload`) and how far a match got (`progress`).
- `ballchasing`: an authenticated ballchasing.com API session.
- `jobs`: `require_env`, `exit_on_error`, `parse_count`, `resolve_host_dir` and `use_published_db` for the job entry points and the orchestrator. `parse_count` checks a count setting such as `SCRAPE_COUNT` or `BATCH_SIZE`. `resolve_host_dir` finds a `*_HOST_DIR` folder for a program that runs on the host, such as the renderer, relative to its folder as Docker Compose does. `use_published_db` points such a program at the DB's published port, `127.0.0.1:${POSTGRES_HOST_PORT}`.
- `media`: `probe` and `run` for ffprobe and ffmpeg, which must be on the PATH, and `MediaError` when they fail.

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
