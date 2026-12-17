# Renderer

One-shot job that records the replay of one `downloaded` match from the view of the pro player its video is about, then marks the match `rendered`.

Unlike the other jobs, it runs on **Windows**, outside Docker. It drives Rocket League (with BakkesMod) and OBS, which must be open on the same PC. Run it from PowerShell or cmd, not WSL: BakkesMod rcon and the OBS WebSocket only listen on the Windows localhost.

On each run it:

1. Takes the next match with status `downloaded`, from the oldest video first, and locks its row until the run ends. Rows locked by another renderer are skipped.
2. Leaves any replay Rocket League is in, and switches OBS to its `autohighlights` profile and scene collection.
3. Loads `<folders.replays>/<ballchasing_id>.replay` paused on its first frame, through the AutoHighlights BakkesMod plugin (`plugin/AutoHighlights.cpp`).
4. Finds the player the match's video is about, so every match of a video shows the same one, MVP or not.
   - It finds them by platform ID: SteamID or Epic account ID.
   - As a last resort it matches the exact name on the same team. ballchasing sometimes changes special characters in names.
5. Follows that pro in player view, using their own camera settings and ball cam, as they played.
   - The replay controls and name tags are hidden.
   - The scoreboard, the clock and the pro's boost meter stay.
6. Brings Rocket League to the foreground, starts recording and resumes the replay. From then on, the plugin logs every player's boost, and the followed pro's car, the ball and the camera, on every frame the game draws.
7. When the replay ends, it stops recording and saves the video as `<folders.renders>/<ballchasing_id>.mp4`: at the size and frame rate of `[renderer]` in `settings.toml` (2560x1440 at 60 fps in the example), H.264, with game sound. Then it goes back to the main menu.
   - Next to the video it saves the boost log as `<ballchasing_id>.boost.csv`, with the players in `replay_players` order. The editor draws its HUD from it. See the editor's [boost timeline](../editor/README.md#boost-timeline).
   - It also saves the POV log as `<ballchasing_id>.pov.csv`. The metadata job picks the thumbnail's moment from it. See its [POV timeline](../metadata/README.md#pov-timeline).
   - The times of both logs are counted back from the moment the renderer asked OBS to stop, where the video ends. The start of the recording is not used: OBS reports it late, by its encoder's delay (about 0.3 s).
   - A demolished car stays in a replay, hidden until it respawns. The plugin logs it as out of play.
8. Records the video and its two logs in `match_files`, for the [cleaner](../cleaner/README.md). Sets the match to `rendered` and stores every player of the replay in `replay_players`, with the names the game shows and the followed pro marked as the POV. The editor puts them in its intro.

If there is no `downloaded` match, it prints a message and exits without error.

**Leave the PC alone while it records.** Rocket League mutes its sound when it is not the focused window, so the render stops if the game loses focus.

## Failures

| What went wrong | What happens to the match |
|---|---|
| **The replay can never be rendered:** the video's player is not in it, or Rocket League reports the file as corrupted | Set to `failed` right away, with the reason in `error` |
| **The replay did not render, possibly because of the replay itself:** it never started, playback got stuck, the pro's view was lost, or the game stopped responding | `render_attempts` goes up and the match stays `downloaded` for the next run. On its last attempt, `max_attempts` (3 in the example), it is set to `failed` |
| **The setup is at fault**, not the match | Nothing is written to the DB. The match stays `downloaded` and its attempts don't change. The message says what to fix, and the exit code what kind of fault it is |

Setup faults, by exit code (see [common's exit codes](../common/README.md#exit-codes)):
- **79** (needs you at the PC): Rocket League, BakkesMod or OBS is not open, crashed or is not set up; the plugin is outdated or wrote no boost or POV log; Rocket League lost focus; OBS got no game sound in the first `sound_check_seconds`. The [orchestrator](../orchestrator/README.md#when-it-needs-you) asks you to fix it, then renders the match again.
- **78** (setup): less free disk space than `min_free_disk_gb` (a render takes about 1.2 GB per minute, and up to about 2 in some arenas), the replay file is missing, a setting is missing, or a DB or file error.

A match the replay itself failed (set to `failed`, or a counted attempt) exits with code 1.

A `failed` match leaves its video, which becomes `incomplete`, and the scraper finds it [another match](../scraper/README.md#a-video-that-lost-a-match).

Whatever goes wrong, the renderer stops the OBS recording, deletes the partial video and logs, and leaves the replay.

If the job is killed mid-run, the DB rolls the claim back. Leftover partial files in `<folders.renders>/.partial` are deleted at the next start.

## Setup

Once per PC:

1. **Python.** Install Python 3.13 or newer for Windows. Then, from the `renderer` folder:

   ```powershell
   py -m venv .venv-win
   .venv-win\Scripts\pip install -r requirements.txt -e ..\common
   ```

2. **Rocket League** with [BakkesMod](https://bakkesmod.com):
   - **Settings > Audio:** set Music Volume to 0. Videos get game sounds only.
   - **Settings > Video:** use Windowed or Borderless at the size of `[renderer]` in `settings.toml` (2560x1440 in the example), with VSync off and a frame rate cap above its `fps` (120 or more for 60), so every frame OBS records is a fresh one. Another resolution works, but OBS scales it, which looks softer.
   - Keep the size of the game's own HUD as it is. The editor places its boost HUD beside the scoreboard as the game draws it now (see the editor's [overlays](../editor/README.md#overlays)).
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
   - On its first run, the renderer creates the `autohighlights` scene collection, with a `game` scene and a `Game Capture` source. On each run it sets the video to the size and frame rate of `[renderer]`. OBS stays on this profile and scene collection afterwards; switch back to your own from the **Profile** and **Scene Collection** menus.
5. **`.env`.** Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). The renderer reaches the DB at `127.0.0.1:${POSTGRES_HOST_PORT}`. To use another DB, set `POSTGRES_HOST` and `POSTGRES_PORT`.
6. **`settings.toml`.** Set `[renderer]` (see the [orchestrator's settings](../orchestrator/README.md#settings)). `folders.replays` and `folders.renders` must be folders Windows can reach.

The orchestrator starts the DB (see `db/README.md`) before it runs the renderer, and passes it its settings and folders. It refuses to run without them.

## Run

The [orchestrator](../orchestrator/README.md) runs it once per match of its batch's videos, with `.venv-win\Scripts\python.exe`. To run it by itself, open OBS, then Rocket League with BakkesMod injected, and stay at the main menu. Then from the `orchestrator` folder (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job renderer
```

At the end it prints:

- How many frames OBS skipped. Many skipped frames mean the GPU is too busy. Capping Rocket League's frame rate leaves OBS more headroom.
- How many frames per second Rocket League drew, on average and at its lowest. If it drew fewer than the frames per second OBS records, OBS repeats frames and the video stutters, so the renderer prints a warning.
- How long the whole run took.

## Check

To check that a render could start, without rendering anything, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job renderer --check
```

With the DB up, and Rocket League (BakkesMod injected) and OBS open, it makes sure:

- the renders folder has `min_free_disk_gb` free
- it can connect to the DB
- BakkesMod rcon takes its password
- Rocket League runs the AutoHighlights plugin at the version the renderer needs. It loads the plugin if needed, as a render does.
- OBS is reachable, not recording, and has the `autohighlights` profile with the right output settings
- OBS's Game Capture finds the Rocket League window

To check OBS, it switches OBS to the `autohighlights` profile and scene collection, as a render does. It loads no replay, doesn't take the focus and deletes no file. Then it prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a render would give: 79 for the game, BakkesMod or OBS, and 78 for the rest. The orchestrator runs this check before each run.

## Tests

Finding the player in a replay, and the timing of the boost and POV logs, have unit tests:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
