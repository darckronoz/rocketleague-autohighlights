# Metadata

One-shot job that gives the video of one `edited` match its YouTube thumbnail, title and description. The uploader only takes matches that have them.

On each run it:

1. Loads the badge, `<folders.assets>/<badge>`, with `badge` from `[metadata]` in `settings.toml`, and trims the transparent margin around it.
2. Takes the oldest `edited` match that has no `video_title` yet, and locks its row until the run ends. Rows locked by another metadata job are skipped.
3. Reads the POV log the renderer saved next to the render, `<folders.renders>/<ballchasing_id>.pov.csv`, and picks the thumbnail's moment from it (see [the moment](#the-moment)).
4. Cuts that frame out of the rendered video, `<folders.renders>/<ballchasing_id>.mp4`. The render has no boost HUD or intro on it. The frame is zoomed `zoom` times on the car and the ball (1.5 in the example), which leaves out the game's scoreboard and boost meter, and scaled to `thumbnail_width` x `thumbnail_height` (1280x720 in the example).
5. Draws the thumbnail with headless Chromium, in the channel's language: the frame, with the badge and the POV player's name in a band across the top. The page is the editor's `overlays/thumbnail.html`, so it has the videos' look (see the editor's [overlays](../editor/README.md#overlays)).
6. Saves it as `<folders.thumbnails>/<ballchasing_id>.png`. It is drawn in the work folder `<folders.thumbnails>/.partial/<ballchasing_id>/` first, then moved there once complete, and the work folder is deleted.
7. Records the thumbnail in `match_files`, for the [cleaner](../cleaner/README.md), and writes the title and the description in `video_title` and `video_description` (see [the title and description](#the-title-and-description)), then prints the POV player, the moment, the title and how long it took.

If there is no such match, it prints a message and exits without error.

## The moment

The POV player is in the air, the ball is in front of their car, and they are about to hit it. It is the frame the game drew where all of these hold, and the car is the highest. The numbers are `[metadata.moment]` in `settings.toml`; the ones below are the example's:

- The car is off the ground and the walls, at least 300 units high (`min_air_height`). A car on the ground is about 17 high.
- The ball is 200 to 900 units from the car, centre to centre (`min_ball_distance`, `max_ball_distance`), at most 40 degrees off where the car's nose points (`max_front_degrees`).
- The car comes within 220 units of the ball (`contact_distance`) in the next 0.5 s (`hit_window_seconds`): it hits it.
- Seen through the camera, the car and the ball both show whole in the zoomed frame, below the name's band, and the car covers at most a sliver of the ball (`max_car_over_ball`).

If the player never does that in the air, the same rules without the first one pick a hit on the ground or a wall.

The zoomed frame is centred across, which leaves out the boost meter. It slides up or down, between the bottom of the scoreboard and the bottom of the frame, to where there is as much room above the car and the ball as below them.

The zoomed frame and the band are in `framing.py`.

### POV timeline

The renderer's plugin logs the POV player's car, the ball and the camera on every frame the game draws, about 240 times a second. The header is:

```
seconds_to_end,car_x,car_y,car_z,car_pitch,car_yaw,car_roll,car_on_ground,car_on_wall,ball_x,ball_y,ball_z,camera_x,camera_y,camera_z,camera_pitch,camera_yaw,camera_roll,camera_fov
```

- Times are counted back from the end of the render, like the boost timeline's.
- Locations are in Unreal units and rotations in UnrealRot (65536 per turn). `car_on_ground` and `car_on_wall` are 0 or 1. The camera's FOV is horizontal, in degrees.
- The car's fields are empty while it is out of play, and the ball's while there is no ball in play, as after a goal.

The job projects the car and the ball through the camera to see where they show in the frame.

## The title and description

The title is one of `title_phrases` in `[metadata]` of `settings.toml`, with the POV player's in-game name as `{name}`, the name the video's intro shows. For example, "SirRex dominando SSL, no tiene comparación". `title_tag`, such as ` | Rocket League competitivo de alto nivel`, is added when the title stays within YouTube's 100 characters. With the example's phrases, that is always the case for names of up to 22 characters.

A player does not get a phrase they already had until they have had them all. `<` and `>` are dropped from the name, because YouTube does not allow them.

The description is `description`, the same for every video.

## Failures

- **The match has no POV log, or it is broken** (not a UTF-8 CSV file, or a row that is not a POV sample, such as a camera FOV outside 0 to 180): it was rendered before the renderer saved the POV log, or the file is broken. The match is set to `failed`, with the reason in its `error` column, and the job exits with code 1. To give it a thumbnail, set it back to `ready` so it goes through the jobs again: the [cleaner](../cleaner/README.md) deletes the files of a failed match.
- **The POV player never hits the ball with it in front of their car and in the frame**, the match has no POV player, or their name is too long for any title: the match is set to `failed`, as above. The title is chosen first, so a name too long for any title leaves no thumbnail behind.
- **ffmpeg or ffprobe cannot read the rendered video**: the match is set to `failed`, with the end of ffmpeg's output in its `error` column.
- **Anything else**: nothing is written to the DB, so the match stays as it is. The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): headless Chromium fails, or ffmpeg was stopped by a signal, such as when memory runs out. The [orchestrator](../orchestrator/README.md) tries again after a wait.
  - **78** (setup): the rendered video or the badge is missing, the badge is invalid, the disk fills up while ffmpeg writes, a setting is missing, or a disk or DB error.
- **The job is killed mid-run**: the DB rolls the claim back. The next run of that match clears its leftover work folder.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). Set `[metadata]` and `[metadata.moment]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)). `folders.renders` is where the renderer saves its videos and logs, and `folders.thumbnails` sets where the thumbnails go: `data/thumbnails` at the repo root in the example, which is ignored by git.
2. Put the SSL badge as `ssl.png`, or the name in `metadata.badge`, in `folders.assets`: `data/assets` at the repo root in the example. It is a PNG with a transparent background. It is not in git: add a picture you are allowed to use.
3. The orchestrator starts the DB (see `db/README.md`) before it runs the job, which joins its `autohighlights` network.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job metadata
```

The image installs ffmpeg, Playwright's headless Chromium (with the fonts it needs for names in other scripts) and the shared [`common`](../common/README.md) package. It takes the editor's `overlays` folder as an extra build context, at the same place relative to the job as in the repo. It mounts `folders.renders` and `folders.assets` read-only.

The [orchestrator](../orchestrator/README.md) runs it once per match of its batch, and passes it its settings and folders. It refuses to run without them.

## Check

To check the setup without making any thumbnail, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job metadata --check
```

It reads its settings, makes sure the badge in `folders.assets` is a valid SSL badge, as a run does first, and connects to the DB, then prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests check the phrases, pick moments from made-up flights at the ball, cut frames out of short generated videos and draw the page with Playwright's Chromium. They need `ffmpeg` and `ffprobe` on the PATH. From the `metadata` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/playwright install --with-deps chromium-headless-shell
.venv/bin/python -m pytest
```
