# Editor

One-shot job that puts an intro and an outro on the video of one `rendered` match, then marks the match `edited`.

On each run it:

1. Takes the oldest match with status `rendered` and locks its row until the run ends. Rows locked by another editor are skipped.
2. Reads `<RENDERS_HOST_DIR>/<ballchasing_id>.mp4`, and the replay's players that the renderer stored in `replay_players`.
3. Draws the two overlays with headless Chromium, one transparent PNG per video frame, in `<EDITS_HOST_DIR>/.partial/<ballchasing_id>/`:
   - **Intro** (4.5 s, over the kickoff). Two see-through slabs, blue and orange, slam together on a diagonal seam. The players' names come out of the seam, with the POV player marked, and a "VS" is stamped on it. A header reads `RANKED 2V2 / POV <PRO>`. Then everything collapses into the seam.
   - **Outro** (5 s end card). A rank bar climbs DIAMANTE → CAMPEÓN → GRAN CAMPEÓN → SSL and bursts. Then "¡SUSCRÍBETE Y SUBIRÁS A SSL!" lands, and a cursor clicks the SUSCRÍBETE button, which turns into SUSCRITO.
4. Writes the edited video with ffmpeg in one pass:
   - The intro is drawn over the first 4.5 s, with the game sound.
   - The last frame is held for 5 s, dimmed, with the outro drawn over it. The game sound fades out over the last 0.5 s of gameplay, so the end card is silent.
   - Video: H.264 (libx264, CRF 20, preset medium) at the render's size and frame rate. At 2560x1440 60 fps that is 50 to 80 Mbps depending on the arena, about 0.4 to 0.6 GB per minute. Audio: 192 kbps AAC.
5. Saves it as `<EDITS_HOST_DIR>/<ballchasing_id>.mp4`. It is written in the work folder first and moved there once complete. Then it deletes the work folder.
6. Sets the match to `edited`, then prints the POV, the length before and after, and how long it took.

The rendered video stays in `RENDERS_HOST_DIR`.

If there is no `rendered` match, it prints a message and exits without error.

On a 24-thread PC the overlays take about 1.5 minutes to draw, and encoding takes about as long as the video: a 5-minute render took 7.5 minutes in all.

## Failures

- **The match has no `replay_players`**: it was rendered before the renderer stored them. The match is set to `failed`, and the job exits with code 1. To edit it, set it back to `downloaded` so it is rendered again.
- **ffmpeg cannot read or write the video**: the match is set to `failed`, with the end of ffmpeg's output in its `error` column, and the job exits with code 1. That match is not tried again.
- **The rendered video is missing, there is less free space than the rendered video takes, headless Chromium fails, or a disk or DB error**: nothing is written to the DB, so the match stays `rendered` for the next run. The job exits with code 1.
- **The job is killed mid-edit**: the DB rolls the claim back, so the match stays `rendered`. The next run of that match clears its leftover work folder.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `RENDERS_HOST_DIR` is where the renderer saves its videos. `EDITS_HOST_DIR` sets where the edited videos go. It defaults to `data/edits` at the repo root, which is ignored by git.
2. Start the DB (see `db/README.md`). The editor joins its `autohighlights` network.

## Run

From the `editor` folder:

```bash
docker compose --env-file ../.env run --rm --build editor
```

The image installs ffmpeg, Playwright's headless Chromium (with the fonts it needs for names in other scripts) and the shared [`common`](../common/README.md) package.

## Overlays

The pages are in `overlays/`: `intro.html`, `outro.html`, and the shared `overlay.css` and `overlay.js`. They use Barlow Condensed (`overlays/fonts`, SIL Open Font License).

- **Layout.** A page is laid out in 1920x1080 CSS pixels and scaled to the video's size.
- **Ready signal.** Once its fonts are loaded and its names fit, it sets `data-ready` on `<html>`. `data-seconds` there says how long it lasts.
- **Animations.** All motion is CSS animations that start when the page loads. The editor stops every animation at each frame's time, so the frames are exact. A rule in `overlay.css` makes every animation keep its first keyframe before it starts and its last after it ends. Don't animate the same property of one element with two animations: nest elements instead.

To preview a page, open it in a browser. The animation plays once; reload to play it again.

```
overlays/intro.html?blue=SirRex&blue=Ice&orange=Drzbble&orange=MKT_SENJU&pov=SirRex
overlays/outro.html
```

## Tests

The tests run ffmpeg on short generated videos and draw the pages with Playwright's Chromium, so they need `ffmpeg` and `ffprobe` on the PATH. From the `editor` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/playwright install --with-deps chromium-headless-shell
.venv/bin/python -m pytest
```
