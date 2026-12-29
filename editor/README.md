# Editor

One-shot job that makes one video out of its 2 to 4 `rendered` matches: it puts a boost HUD and an intro on each match, joins them, and adds the outro at the end. Then it marks the video `edited`. With `shorts.enabled`, it first makes the vertical short of each match from its player's goals in it (see [Shorts](#shorts)). A script of its own makes the "Top 20 goals" videos (see [Tops](#tops)).

The matches play from the best to the worst: the ones the player won first, then by their points, then by their goals (`best_first` in [`common`](../common/README.md)).

On each run it:

1. Takes the oldest video whose matches are all `rendered` and locks its row until the run ends. Rows locked by another editor are skipped.
2. Reads, for each match, `<folders.renders>/<ballchasing_id>.mp4`, the boost timeline the renderer saved next to it as `<ballchasing_id>.boost.csv`, and the replay's players that the renderer stored in `replay_players`. With shorts on, it makes the short of each match from its render, and records each at once, so a full edit that fails later doesn't lose them. Then it writes each match as one part of the video, in `<folders.edits>/.partial/<video id>/`, as steps 3 to 5 say.
3. Draws the overlays with headless Chromium, one transparent PNG per video frame, in the same work folder. Their texts are `[editor.texts]` in `settings.toml`, in the channel's language; the ones below are the example's:
   - **Intro** (4.5 s, over each match's kickoff). Two see-through slabs, blue and orange, slam together on a diagonal seam. The players' names come out of the seam, with the POV player marked, and a "VS" is stamped on it. A header reads the match's kind and whose view it is, `RANKED 2V2 / POV <PRO>`, or `SSL 2V2 / POV <PRO>` for a private match: `ranked_header` or `private_header` of `[editor.texts]`, by the match's playlist. It sits under a plate with the match's number in the video, `PARTIDA 1`. The names are the ones the scraper's list gives the players' accounts, in `players` of `[scraper]`, else the ones the game shows. Then everything collapses into the seam.
   - **Outro** (5 s end card, after the last match only). A rank bar climbs DIAMANTE → CAMPEÓN → GRAN CAMPEÓN → SSL and bursts. Then "¡SUSCRÍBETE Y SUBIRÁS A SSL!" lands, and a cursor clicks the SUSCRÍBETE button, which turns into SUSCRITO.
4. Draws the **boost HUD** with headless Chromium, in pieces kept in memory: its plates once, then each player's row at every boost value. The HUD has one dark see-through plate per team on each side of the game's scoreboard, blue on the left and orange on the right. Each row shows a player's name, the same as in the intro, their boost from 0 to 100 and a thin bar in the team's colours. The POV player's name and boost are gold. While a player is demolished, their row dims and reads DEMO.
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

The renderer saves every player's boost, about 240 times a second, in `<ballchasing_id>.boost.csv`. The header is `seconds_to_end` and then the players' names as the game shows them, in `replay_players` order. Each row has its time, counted back from the end of the render, then each player's boost from 0 to 100, or -1 while their car is out of play.

- The HUD shows each frame with the last row at or before it. It matches the game's own boost meter to within a frame.
- A player out of play for `min_demolished_seconds` or more is demolished: a demolished car respawns after 3 s. At a kickoff, every car is out of play for a few frames. Those rows keep the boost from before.

## Shorts

With `shorts.enabled` in `settings.toml`, each match of a video also gets one vertical short, 30 to 60 s, made of the goals the video's player scored in that match. A video of 2 to 4 matches gives up to 4 shorts. They're picked and made in the video's order of matches, before the full video. Their settings are `[shorts]` (see the [orchestrator's settings](../orchestrator/README.md#settings)).

### Which goals

- A play is one goal of the match that the renderer credited to the video's player and timed on the match's render. The plays follow the order the goals were scored in.
- A match whose goals weren't all captured gets no short, and the log says why. So does a match without a goal of the player's timed on its render. The video's other matches still get theirs.
- A play shows `seconds_before` its goal and `seconds_after` it. It never starts before the previous goal plus `previous_goal_gap_seconds`, which skips that goal's replay and kickoff, nor before the end of the previous play, and it ends before the next goal. So no play shows another goal or repeats a moment. A goal next to one whose time is unknown is left out, as its play could show that one.
- If the plays last under `min_seconds`, their build-ups are lengthened evenly within those limits. If they still can't reach it, the match gets no short. Over `max_seconds`, the build-ups are shortened evenly down to `min_build_up_seconds`, then the last plays are left out until it fits.
- Every start and end is on the short's frame grid: the render's frame rate, at most `max_fps`. So the short's length is known to the frame before it is made.
- The pick is saved once per match, in `shorts` and `short_plays` (see the [DB](../db/README.md#shorts)), with the `[shorts]` settings it was picked with, even when the match gets no short. A rerun makes the same shorts, never a second one for a match, and a change to `settings.toml` applies from the next pick.
- The log numbers the shorts as the full video numbers its matches: `Short 1:`, `Short 2:`, and so on.

### What it looks like

- `width` x `height`, 1080x1920 in the example, in H.264 with the `crf` and `preset` of `[shorts]`, and the sound in AAC at `audio_bitrate_kbps`.
- The plays one after the other, with hard cuts. The game sound fades in and out over `audio_fade_seconds` at each cut. Each play is cut on the exact frame, and its sound is made exactly as long as its picture, so they stay together after every cut.
- The gameplay, uncropped and sharp, across the middle of the frame, over a blurred copy of itself that fills the rest.
- The label at the top: `label`, where `{name}` is the name the scraper's list gives the video's player, in `players` of `[scraper]`. A player who has left the list keeps their name in the short's match, as the game shows it, or the video's if none is marked. It's in the thumbnail's style, `safe_top_percent` of the height from the top, and keeps `safe_side_percent` of the width clear on each side, shrinking to fit. `label = ""` draws none.

### Files

The short is made in `<folders.shorts>/.partial/<short key>/` and checked. Then it's moved to `<folders.shorts>/rendered/<short key>/short.mp4` and set to `rendered`, with its size, frame rate, length and bytes. The check reads the file with ffprobe:

- its size, H.264 in yuv420p, AAC, and a constant frame rate, the short's
- the picture exactly as long as planned, to half a frame, and the sound as long as it, both from the start
- the file and both streams from `min_seconds` to `max_seconds`

A job stopped after the move but before the DB leaves a file in `rendered/`. The next run checks it, and keeps it or makes it again. The [metadata job](../metadata/README.md#shorts) then gives the short its text, and moves its folder to `<folders.shorts>/ready/<short key>/` with it. The [cleaner](../cleaner/README.md) never deletes the shorts' files.

### When it fails

The video's other shorts, and the full video, are made either way.

- **The short's own fault**: ffmpeg can't make it, it fails its check, its match was rendered again since the pick, or the settings it was picked with no longer pass today's rules. It's set to `failed`, with `failed_stage = render` and the reason in `error`, the log shows a `Warning:` line, and the job goes on with the next short.
- **A temporary error**: headless Chromium fails on the label, or ffmpeg was stopped by a signal, such as when memory runs out. The try is counted in that short's `attempts`, the error is kept, and the job exits with code 75, so the orchestrator tries again after a wait. The next run keeps the shorts already made and goes on from that one. The last of `max_attempts` tries, counted per short, fails the short instead, and the job goes on.
- **The disk fills up, or a file or DB error**: the job exits with code 78, and the try isn't counted.

A failed short isn't tried again: once the cleaner deletes the renders, it can't be.

### Shorts only

`--shorts-only` makes only the shorts of the oldest video that waits for its full edit and has a match whose short isn't picked yet or waits to be rendered: all of that video's shorts that still need it, in one run. It leaves the full edit to a normal run. With shorts off, it exits with code 78. The orchestrator passes it only with [`--job shorts`](../orchestrator/README.md#one-job): in a run, the normal edit makes the shorts.

## Tops

`edit_top.py` makes the video of a "Top 20 goals" (see the [DB](../db/README.md#tops)) from the clips the [renderer](../renderer/README.md#tops) recorded. The [orchestrator](../orchestrator/README.md#top-goals) runs it once the clips are recorded. To run only this part, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job top_edit
```

1. It takes the unfinished top. It never picks one or changes its goals. If there is none, or it lacks goals or clips, or it is already edited, it says so and exits with 0.
2. It checks that every clip is there, that they all have the same size and frame rate, and that there is enough free space.
3. It writes two parts per goal, from the last place to the first, and joins them as it does with matches. The sound fades over `audio_fade_seconds` at both ends of each:
   - **The scorer's view**, with the boost HUD, where the scorer's name is gold. A card comes in across the lower part of the picture with the goal's place, `#20` (`top_place` of `[editor.texts]`), and the scorer's name, in their team's colours. At 3 s it has shrunk into the lower left corner, where it stays until the goal's replay ends. The names are those the scraper's list gives the players' accounts, else those the game shows.
   - **The transition** (1.5 s) goes over the last 0.5 s of the scorer's view and the start of the replay, so it adds no time. Bands sweep in until they cover the picture, which is where the video cuts, and the word `REPLAY` (`replay_tag` of `[editor.texts]`) is stamped on them with a red circle. Then they sweep out, and the word shrinks into the upper right corner. It is the same for every goal, so it's drawn once.
   - **The slow-motion replay**, with the small card and the small `REPLAY`. After the one of the first place comes the outro, under which both fade out.
4. It saves the video as `<folders.edits>/top-<top ID>.mp4`, and in the DB its name and when each goal starts. The starts are right to the frame. A top of 20 goals, 9 minutes at 2560x1440 60 fps, took 19 minutes to make on a 24-thread PC, and 5.4 GB.

It shows only the part of each clip that the DB says, cut on the exact frame. To make the video again, delete its file and run the job again. It also makes it again if one of its goals was dropped.

| What went wrong | What happens |
|---|---|
| ffmpeg or ffprobe can't read a clip, the clip is too short, or its boost log is missing data or isn't for its players | The clip is forgotten, which counts as a failed try of its goal, and the job exits with code 1. The renderer records it again, or drops a goal that is out of tries |
| A clip's file is missing, the clips differ in size or frame rate, or the disk is full | Exit code 78. Nothing is written to the DB |
| Headless Chromium fails, or ffmpeg was stopped by a signal | Exit code 75. Nothing is written to the DB |

Its `--check` connects to the DB and checks that it can write to `folders.edits`.

## Failures

- **A short fails**: see [When it fails](#when-it-fails). The other shorts and the full video go on.
- **A match has no `replay_players`**, or **no playlist the intro has a header for** (only matches saved before 2026-12-16 have none), or **its boost timeline is missing, is not a UTF-8 CSV file, or is not for its players**, or **ffmpeg or ffprobe cannot read its render or write its part**: that match is set to `failed`, with the reason in its `error` column, and the job exits with code 1. Its video becomes `incomplete`, and the scraper finds it [another match](../scraper/README.md#a-video-that-lost-a-match). The matches that were fine are not rendered again.
- **ffmpeg can't join the parts**: no match is at fault, so the video is set to `failed`, with the end of ffmpeg's output in its `error` column, and the job exits with code 1.
- **Anything else**: nothing is written to the DB, so the video waits for the next run. The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): headless Chromium fails, or ffmpeg was stopped by a signal, such as when memory runs out. The [orchestrator](../orchestrator/README.md) tries again after a wait.
  - **78** (setup): a rendered video is missing; the renders don't all have the same size and frame rate, because OBS's settings changed between them, so they can't be joined; there is less free space than the renders take; the disk fills up while ffmpeg writes; a missing setting; `--shorts-only` with shorts off; a disk or DB error.
- **The job is killed mid-edit**: the DB rolls the claim back, so the video waits for the next run, which clears its leftover work folder and starts it over.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). Set `[editor]` and `[editor.texts]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)). `folders.renders` is where the renderer saves its videos, and `folders.edits` sets where the edited videos go: `data/edits` at the repo root in the example, which is ignored by git. With `shorts.enabled`, the shorts go in `folders.shorts`.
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

It builds the image first, with ffmpeg and Chromium. The check then reads its settings, connects to the DB, checks that it can write to `folders.shorts` if shorts are on, and prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Overlays

The pages are in `overlays/`: `intro.html`, `outro.html`, `hud.html`, `goal_card.html`, `replay_transition.html`, `short_label.html`, and the shared `overlay.css` and `overlay.js`. They use Barlow Condensed (`overlays/fonts`, SIL Open Font License). `thumbnail.html` and `top_thumbnail.html` are here too, so the thumbnails share the videos' look, but the [metadata job](../metadata/README.md) draws them, not the editor.

- **Layout.** A page is laid out 1920 CSS pixels wide, as tall as the video's shape makes it (1080 for the videos, 3413 for the shorts), and scaled to the video's size.
- **Texts.** Every page's query has `lang`, the channel's language. The editor's pages also get every text of `[editor.texts]` under its name there, with one `ranks` per rank, and each page reads its own. A text too long for its place shrinks to fit, down to a smallest size.
- **Ready signal.** Once its fonts are loaded and its texts fit, it sets `data-ready` on `<html>`. `data-seconds` there says how long it lasts.
- **Animations.** All motion is CSS animations that start when the page loads. The editor stops every animation at each frame's time, so the frames are exact. A rule in `overlay.css` makes every animation keep its first keyframe before it starts and its last after it ends. Don't animate the same property of one element with two animations: nest elements instead.
- **HUD.** `hud.html` is not animated. Its `setBoost(row, value)` shows a row's boost, and -1 shows it demolished. The editor cuts each row out of the page by its box, so a row must draw nothing outside its box, and rows must not overlap.
  - The plates sit beside Rocket League's scoreboard as the game draws it in the renders: `--board-half` and `--board-gap` in `hud.html`. If the game's HUD scale changes, update them.
- **Tops' card.** `goal_card.html` stays in the lower third of the picture, so the play is in sight, and clear of the game's boost meter in the right corner: `MAX_SLAB` is the widest it gets.
- **Tops' transition.** `replay_transition.html` must cover every pixel on the frames before and after its `data-cut-seconds`. The editor holds its last frame, and the card's, so both must end as they are to stay.
- **Short's label.** `short_label.html` is not animated: the editor draws it once, as one transparent picture of the short's size, and lays it over every frame. At `safe_top_percent` 25, the most allowed, it still ends above the gameplay, which starts 34 % of the way down a 9:16 short.
- **Thumbnail.** `thumbnail.html` is not animated either. It shows the frame the metadata job picked, with the SSL badge and the POV player's name in a band across the top. The metadata job keeps the car and the ball below that band, so if the band's height changes, update `BAND_HEIGHT` in `metadata/framing.py`.
- **A top's thumbnail.** `top_thumbnail.html` isn't animated. A dark slanted slab on the left holds the SSL badge, the series' texts and the top's number on a gold plate. Beside it is the frame of the best goal, with stronger colours. The frame is moved to the right, as the director camera keeps the play near its middle, which the slab would cover.

To preview a page, open it in a browser, with the example's texts below. The animation plays once; reload to play it again. The HUD takes an optional `pov`, and an optional `boost` per row, blue rows first.

```
overlays/intro.html?blue=SirRex&blue=Ice&orange=Drzbble&orange=MKT_SENJU&pov=0&number=1&total=3&lang=es&match_number=PARTIDA+{number}&blue_team=AZUL&orange_team=NARANJA&header=RANKED+{size}V{size}&pov_header=POV+{name}&pov_tag=POV&versus=VS
overlays/outro.html?lang=es&ranks=DIAMANTE&ranks=CAMPEÓN&ranks=GRAN+CAMPEÓN&ranks=SSL&subscribe_title=¡SUSCRÍBETE&promise=Y+SUBIRÁS+A+{rank}!&subscribe_button=SUSCRÍBETE&subscribed_button=SUSCRITO
overlays/hud.html?blue=SirRex&blue=Ice&orange=Drzbble&orange=MKT_SENJU&pov=0&boost=78&boost=21&boost=-1&boost=100&lang=es&demolished=DEMO
overlays/goal_card.html?place=20&name=Zen&team=orange&lang=es&top_place=%23{place}
overlays/replay_transition.html?lang=es&replay_tag=REPLAY
overlays/thumbnail.html?frame=<frame.png>&badge=../../data/assets/ssl.png&name=SirRex&lang=es
overlays/top_thumbnail.html?frame=<frame.png>&badge=../../data/assets/ssl.png&top=TOP%2020&title=MEJORES%20GOLES&number=%231&lang=es
overlays/short_label.html?text=SirRex&top=12&side=8&lang=es
```

## Tests

The tests run ffmpeg on short generated videos, draw the pages with Playwright's Chromium, build HUD frames from made-up pieces, join parts, and pick and make shorts on a fake DB, so they need `ffmpeg` and `ffprobe` on the PATH. From the `editor` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/playwright install --with-deps chromium-headless-shell
.venv/bin/python -m pytest
```
