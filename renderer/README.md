# Renderer

One-shot job that records the replay of one `downloaded` match from a pro player's view, then marks the match `rendered`.

Unlike the other jobs, it runs on **Windows**, outside Docker. It drives Rocket League (with BakkesMod) and OBS, which must be open on the same PC. Run it from PowerShell or cmd, not WSL: BakkesMod rcon and the OBS WebSocket only listen on the Windows localhost.

On each run it:

1. Takes the oldest match with status `downloaded` and locks its row until the run ends. Rows locked by another renderer are skipped.
2. Leaves any replay Rocket League is in, and switches OBS to its `autohighlights` profile and scene collection.
3. Loads `<REPLAYS_HOST_DIR>/<ballchasing_id>.replay` paused on its first frame, through the AutoHighlights BakkesMod plugin (`plugin/AutoHighlights.cpp`).
4. Picks the pro to follow, in this order: the MVP, a pro on the winning team, then the first pro. If that pro is not in the replay, it tries the next one.
   - It finds the pro by platform ID: SteamID or Epic account ID.
   - As a last resort it matches the exact name on the same team. ballchasing sometimes changes special characters in names.
5. Follows that pro in player view, using their own camera settings and ball cam, as they played.
   - The replay controls and name tags are hidden.
   - The scoreboard, the clock and the pro's boost meter stay.
6. Sets the replay to play `RENDER_SPEED` times faster than normal (see [Speed](#speed)).
7. Brings Rocket League to the foreground, starts recording and resumes the replay.
8. When the replay ends, it stops recording and saves the video as `<RENDERS_HOST_DIR>/<ballchasing_id>.mp4`: 1920x1080 at `VIDEO_FPS` × `RENDER_SPEED` fps, H.264, with game sound. Then it goes back to the main menu.
9. Sets the match to `rendered`, stores the followed pro in `rendered_player` and the speed in `render_speed`.

If there is no `downloaded` match, it prints a message and exits without error.

**Leave the PC alone while it records.** Rocket League mutes its sound when it is not the focused window, so the run stops if the game loses focus.

## Failures

| What went wrong | What happens to the match |
|---|---|
| **The replay can never be rendered:** none of its pro players is in the replay, or Rocket League reports the file as corrupted | Set to `failed` right away, with the reason in `error` |
| **The replay did not render, possibly because of the replay itself:** it never started, playback got stuck, the pro's view was lost, or the game crashed | `render_attempts` goes up and the match stays `downloaded` for the next run. On the 3rd attempt it is set to `failed` |
| **The setup is at fault**, not the match | Nothing is written to the DB. The match stays `downloaded` and its attempts don't change. The message says what to fix |

Setup faults include:
- Rocket League, BakkesMod or OBS is not open or not set up.
- The plugin is outdated.
- Rocket League lost focus, or OBS got no game sound in the first 15 s.
- Less than 20 GB of free disk space. A video takes up to about 0.8 GB per minute of replay, at any speed.
- The replay file is missing.
- A DB error.

Whatever goes wrong, the renderer stops the OBS recording, deletes the partial video and leaves the replay.

If the job is killed mid-run, the DB rolls the claim back. Leftover partial videos in `<RENDERS_HOST_DIR>/.partial` are deleted at the next start.

## Setup

Once per PC:

1. **Python.** Install Python 3.13 or newer for Windows. Then, from the `renderer` folder:

   ```powershell
   py -m venv .venv-win
   .venv-win\Scripts\pip install -r requirements.txt -e ..\common
   ```

2. **Rocket League** with [BakkesMod](https://bakkesmod.com):
   - **Settings > Audio:** set Music Volume to 0. Videos get game sounds only.
   - **Settings > Video:** use Windowed or Borderless, with VSync off and a frame rate cap of at least the recording fps (see [Speed](#speed)): 250 or Uncapped to record at 240 fps. Any resolution works; OBS scales it to 1080p.
3. **The AutoHighlights plugin.** In Visual Studio Installer, add the **Desktop development with C++** workload. Then run:

   ```powershell
   renderer\plugin\build.bat
   ```

   This builds `AutoHighlights.dll`, copies it into BakkesMod and allows its commands over rcon. Run it again whenever the plugin changes. If the game is running, first run `plugin unload autohighlights` in the BakkesMod console (F6).
4. **OBS** 30 or newer:
   - **Tools > WebSocket Server Settings:** enable the WebSocket server. The renderer reads the port and password from OBS's own config.
   - **Profile > New:** create a profile named `autohighlights`. In **Settings > Output** (Output Mode: Simple), under Recording, set:
     - Recording Quality: **High Quality, Medium File Size**
     - Recording Format: **MPEG-4 (.mp4)** (Hybrid MP4 also works)
     - Encoder: **Hardware (NVENC, H.264)**

     OBS doesn't let the WebSocket API change these while it runs, so the renderer only checks them.
   - On its first run, the renderer creates the `autohighlights` scene collection, with a `game` scene and a `Game Capture` source. On each run it sets the video to 1920x1080 at the recording fps. OBS stays on this profile and scene collection afterwards; switch back to your own from the **Profile** and **Scene Collection** menus.
5. **`.env`.** Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`).
   - The renderer reaches the DB at `127.0.0.1:${POSTGRES_HOST_PORT}`. To use another DB, set `POSTGRES_HOST` and `POSTGRES_PORT`.
   - `REPLAYS_HOST_DIR` defaults to `../data/replays` and `RENDERS_HOST_DIR` to `../data/renders`. Both are relative to the `renderer` folder and must be paths Windows can reach.
6. **The DB.** Start it as `db/README.md` describes.

## Run

Open OBS, then Rocket League with BakkesMod injected, and stay at the main menu. From the `renderer` folder:

```powershell
.venv-win\Scripts\python render_replay.py
```

At the end it prints:

- The speed and the recording fps.
- How long the recording is, and how much of the replay it covers.
- How many frames OBS skipped. Many skipped frames mean the GPU is too busy. Capping Rocket League's frame rate leaves OBS more headroom.
- How many frames per second Rocket League drew, on average and at its lowest. If it drew fewer than OBS records, OBS repeats frames and the video stutters, so the renderer prints a warning.
- How long the whole run took.

## Speed

To record faster, the renderer can play the replay faster than normal. Its video is then fast-forward, and the [editor](../editor/README.md) brings it back to normal speed. Two settings in the `.env` file control this:

- `RENDER_SPEED`: how many times faster than normal the replay plays: `1` (the default), `2` or `4`.
- `VIDEO_FPS`: the frame rate of the video once the editor slows it down: `60` (the default) or `30`.

OBS records at `VIDEO_FPS` × `RENDER_SPEED` fps:

| `RENDER_SPEED` | `VIDEO_FPS` 60 | `VIDEO_FPS` 30 | Recording takes |
|---|---|---|---|
| 1 | 60 fps | 30 fps | as long as the replay |
| 2 | 120 fps | 60 fps | half as long |
| 4 | 240 fps | 120 fps | a quarter as long |

Rocket League must draw at least that many frames per second, so raise its frame rate cap to match. The game keeps the pitch of its sounds when the replay plays faster.

## Tests

The pro selection and matching have unit tests:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
