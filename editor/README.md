# Editor

One-shot job that makes one video out of its 2 to 4 `rendered` matches: it puts a boost HUD and an intro on each match, joins them, and adds the outro at the end. Then it marks the video `edited`.

The matches play from the best to the worst: the ones the player won first, then by their points, then by their goals (`best_first` in [`common`](../common/README.md)).

On each run it:

1. Takes the oldest video whose matches are all `rendered` and locks its row until the run ends. Rows locked by another editor are skipped.
2. Reads, for each match, `<folders.renders>/<ballchasing_id>.mp4`, the boost timeline the renderer saved next to it as `<ballchasing_id>.boost.csv`, and the replay's players that the renderer stored in `replay_players`. Then it writes each match as one part of the video, in `<folders.edits>/.partial/<video id>/`, as steps 3 to 5 say.
3. Draws the overlays with headless Chromium, one transparent PNG per video frame, in the same work folder. Their texts are `[editor.texts]` in `settings.toml`, in the channel's language; the ones below are the example's:
   - **Intro** (4.5 s, over each match's kickoff). Two see-through slabs, blue and orange, slam together on a diagonal seam. The players' names come out of the seam, with the POV player marked, and a "VS" is stamped on it. A header reads `RANKED 2V2 / POV <PRO>`, under a plate with the match's number in the video, `PARTIDA 1`. Then everything collapses into the seam.
   - **Outro** (5 s end card, after the last match only). A rank bar climbs DIAMANTE → CAMPEÓN → GRAN CAMPEÓN → SSL and bursts. Then "¡SUSCRÍBETE Y SUBIRÁS A SSL!" lands, and a cursor clicks the SUSCRÍBETE button, which turns into SUSCRITO.
4. Draws the **boost HUD** with headless Chromium, in pieces kept in memory: its plates once, then each player's row at every boost value. The HUD has one dark see-through plate per team on each side of the game's scoreboard, blue on the left and orange on the right. Each row shows a player's name, their boost from 0 to 100 and a thin bar in the team's colours. The POV player's name and boost are gold. While a player is demolished, their row dims and reads DEMO.
5. Writes the part with ffmpeg in one pass:
   - The HUD is drawn over the gameplay. For each video frame, the editor pastes the rows whose boost changed into the HUD and streams it to ffmpeg, so its frames are never stored. It fades in as the intro collapses, and on the last match it fades out as the end card starts.
   - The intro is drawn over the first 4.5 s, with the game sound.
   - The game sound fades out over the last 0.5 s of the match.
   - On the last match, the last frame is held for 5 s, dimmed and silent, with the outro drawn over it.
   - Video: H.264 (libx264) at the render's size and frame rate, with the `crf` and `preset` of `[editor]` in `settings.toml`. With the example's CRF 20 and preset medium, at 2560x1440 60 fps, that is 45 to 115 Mbps depending on the arena, about 0.35 to 0.85 GB per minute. The sound stays uncompressed in the parts.
   - The fades last `hud_fade_seconds` and `audio_fade_seconds`.
6. Joins the parts with ffmpeg. The video is copied as it is, so joining takes seconds and loses no quality. The sound is encoded once for the whole video, as AAC at `audio_bitrate_kbps`, so it has no click or drift where two matches meet.
7. Saves the video as `<folders.edits>/<video id>.mp4`. It is written in the work folder first and moved there once complete. Then it deletes the work folder.
8. Records the edited video in `video_files`, for the [cleaner](../cleaner/README.md), and sets the video to `edited`. Then it prints its matches in order, its length and how long it took.

The rendered videos and their boost timelines stay in `folders.renders`.

If no video has all its matches rendered, it prints a message and exits without error.

On a 24-thread PC each match's overlays take 1 to 1.5 minutes to draw, the HUD's pieces a few seconds, and encoding takes a bit longer than the match: a 10-minute video of 2 matches took 16 minutes in all. While it works, it needs about 1.1 GB per minute of video, for the parts and the video joined from them.

### Boost timeline

The renderer saves every player's boost, about 240 times a second, in `<ballchasing_id>.boost.csv`. The header is `seconds_to_end` and then the players' names, in `replay_players` order. Each row has its time, counted back from the end of the render, then each player's boost from 0 to 100, or -1 while their car is out of play.

- The HUD shows each frame with the last row at or before it. It matches the game's own boost meter to within a frame.
- A player out of play for `min_demolished_seconds` or more is demolished: a demolished car respawns after 3 s. At a kickoff, every car is out of play for a few frames. Those rows keep the boost from before.

## Failures

- **A match has no `replay_players`**, or **its boost timeline is missing, is not a UTF-8 CSV file, or is not for its players**, or **ffmpeg or ffprobe cannot read its render or write its part**: that match is set to `failed`, with the reason in its `error` column, and the job exits with code 1. Its video becomes `incomplete`, and the scraper finds it [another match](../scraper/README.md#a-video-that-lost-a-match). The matches that were fine are not rendered again.
- **ffmpeg can't join the parts**: no match is at fault, so the video is set to `failed`, with the end of ffmpeg's output in its `error` column, and the job exits with code 1.
- **Anything else**: nothing is written to the DB, so the video waits for the next run. The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): headless Chromium fails, or ffmpeg was stopped by a signal, such as when memory runs out. The [orchestrator](../orchestrator/README.md) tries again after a wait.
  - **78** (setup): a rendered video is missing; the renders don't all have the same size and frame rate, because OBS's settings changed between them, so they can't be joined; there is less free space than the renders take; the disk fills up while ffmpeg writes; a missing setting; a disk or DB error.
- **The job is killed mid-edit**: the DB rolls the claim back, so the video waits for the next run, which clears its leftover work folder and starts it over.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). Set `[editor]` and `[editor.texts]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)). `folders.renders` is where the renderer saves its videos, and `folders.edits` sets where the edited videos go: `data/edits` at the repo root in the example, which is ignored by git.
2. The orchestrator starts the DB (see `db/README.md`) before it runs the editor, which joins its `autohighlights` network.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job editor
```

The image installs ffmpeg, Playwright's headless Chromium (with the fonts it needs for names in other scripts) and the shared [`common`](../common/README.md) package.

The [orchestrator](../orchestrator/README.md) runs it once per video of its batch, and passes it its settings and folders. It refuses to run without them.

## Check

To check the setup without editing anything, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job editor --check
```

It builds the image first, with ffmpeg and Chromium. The check then reads its settings, connects to the DB and prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Overlays

The pages are in `overlays/`: `intro.html`, `outro.html`, `hud.html`, and the shared `overlay.css` and `overlay.js`. They use Barlow Condensed (`overlays/fonts`, SIL Open Font License). `thumbnail.html` is here too, so the thumbnails share the videos' look, but the [metadata job](../metadata/README.md) draws it, not the editor.

- **Layout.** A page is laid out in 1920x1080 CSS pixels and scaled to the video's size.
- **Texts.** Every page's query has `lang`, the channel's language. The editor's pages also get every text of `[editor.texts]` under its name there, with one `ranks` per rank, and each page reads its own. A text too long for its place shrinks to fit, down to a smallest size.
- **Ready signal.** Once its fonts are loaded and its texts fit, it sets `data-ready` on `<html>`. `data-seconds` there says how long it lasts.
- **Animations.** All motion is CSS animations that start when the page loads. The editor stops every animation at each frame's time, so the frames are exact. A rule in `overlay.css` makes every animation keep its first keyframe before it starts and its last after it ends. Don't animate the same property of one element with two animations: nest elements instead.
- **HUD.** `hud.html` is not animated. Its `setBoost(row, value)` shows a row's boost, and -1 shows it demolished. The editor cuts each row out of the page by its box, so a row must draw nothing outside its box, and rows must not overlap.
  - The plates sit beside Rocket League's scoreboard as the game draws it in the renders: `--board-half` and `--board-gap` in `hud.html`. If the game's HUD scale changes, update them.
- **Thumbnail.** `thumbnail.html` is not animated either. It shows the frame the metadata job picked, with the SSL badge and the POV player's name in a band across the top. The metadata job keeps the car and the ball below that band, so if the band's height changes, update `BAND_HEIGHT` in `metadata/framing.py`.

To preview a page, open it in a browser, with the example's texts below. The animation plays once; reload to play it again. The HUD takes an optional `pov`, and an optional `boost` per row, blue rows first.

```
overlays/intro.html?blue=SirRex&blue=Ice&orange=Drzbble&orange=MKT_SENJU&pov=SirRex&number=1&total=3&lang=es&match_number=PARTIDA+{number}&blue_team=AZUL&orange_team=NARANJA&header=RANKED+{size}V{size}&pov_header=POV+{name}&pov_tag=POV&versus=VS
overlays/outro.html?lang=es&ranks=DIAMANTE&ranks=CAMPEÓN&ranks=GRAN+CAMPEÓN&ranks=SSL&subscribe_title=¡SUSCRÍBETE&promise=Y+SUBIRÁS+A+{rank}!&subscribe_button=SUSCRÍBETE&subscribed_button=SUSCRITO
overlays/hud.html?blue=SirRex&blue=Ice&orange=Drzbble&orange=MKT_SENJU&pov=SirRex&boost=78&boost=21&boost=-1&boost=100&lang=es&demolished=DEMO
overlays/thumbnail.html?frame=<frame.png>&badge=../../data/assets/ssl.png&name=SirRex&lang=es
```

## Tests

The tests run ffmpeg on short generated videos, draw the pages with Playwright's Chromium, build HUD frames from made-up pieces and join parts, so they need `ffmpeg` and `ffprobe` on the PATH. From the `editor` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/playwright install --with-deps chromium-headless-shell
.venv/bin/python -m pytest
```
