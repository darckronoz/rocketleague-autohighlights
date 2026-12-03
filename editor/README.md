# Editor

One-shot job that edits the video of one `rendered` match and marks the match `edited`. For now it only brings a fast render back to normal speed. Intros and outros come later.

On each run it:

1. Takes the oldest match with status `rendered` and locks its row until the run ends. Rows locked by another editor are skipped.
2. Reads `<RENDERS_HOST_DIR>/<ballchasing_id>.mp4`. The renderer recorded it with the replay playing `render_speed` times faster than normal (see [renderer/README.md](../renderer/README.md#speed)).
3. Writes it at normal speed to `<EDITS_HOST_DIR>/<ballchasing_id>.mp4.part`, then renames it to `<ballchasing_id>.mp4`:
   - **Video:** the frames are copied as they are. Only their timestamps and the stream's frame rate tag change, so the video keeps its quality. A video recorded at 240 fps at 4x becomes 60 fps.
   - **Audio:** it is slowed down at the same pitch (ffmpeg `atempo`), since Rocket League keeps the pitch of its sounds when a replay plays faster. It is encoded again as 192 kbps AAC.
   - At speed 1 the video is copied unchanged.
4. Sets the match to `edited`, then prints the length and frame rate before and after, and how long it took.

The rendered video stays in `RENDERS_HOST_DIR`.

If there is no `rendered` match, it prints a message and exits without error.

## Failures

- **ffmpeg cannot read or write the video**: the match is set to `failed`, with the end of ffmpeg's output in its `error` column, and the job exits with code 1. That match is not tried again.
- **The rendered video is missing, there is less free space than the rendered video takes, or a disk or DB error**: nothing is written to the DB, so the match stays `rendered` for the next run. The job exits with code 1.
- **The job is killed mid-edit**: the DB rolls the claim back, so the match stays `rendered`. The next run overwrites any leftover `.part` file.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `RENDERS_HOST_DIR` is where the renderer saves its videos. `EDITS_HOST_DIR` sets where the edited videos go. It defaults to `data/edits` at the repo root, which is ignored by git.
2. Start the DB (see `db/README.md`). The editor joins its `autohighlights` network.

## Run

From the `editor` folder:

```bash
docker compose --env-file ../.env run --rm --build editor
```

The image installs ffmpeg and the shared [`common`](../common/README.md) package.

## Tests

The tests run ffmpeg on short generated videos, so they need `ffmpeg` and `ffprobe` on the PATH. From the `editor` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
