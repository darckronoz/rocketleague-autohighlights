# Common

Python package (`autohighlights_common`) with the code that more than one job needs:

- `matches`: the `matches` and `match_files` tables: `MatchStatus`, `ProPlayer` (an entry of the `pro_players` JSONB column), `MatchPlayer` (an entry of `replay_players`), `PendingUpload` (an edited match the uploader takes), `ProcessingUpload` (an edited match whose video YouTube is processing), `MatchFolder` and `MatchFile` (a file a job saved for a match, as a data folder and a file name) and `MatchRepository`, which jobs claim matches through, and which stores what each job adds to a match, including the files it saves (`add_files`).
- `ballchasing`: an authenticated ballchasing.com API session.
- `jobs`: `require_env`, `exit_on_error` and `resolve_host_dir` for the job entry points. `resolve_host_dir` finds a `*_HOST_DIR` folder for a job that runs on the host, such as the renderer, relative to the job's folder as Docker Compose does.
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
