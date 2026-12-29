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
6. Brings Rocket League to the foreground, starts recording and resumes the replay. From then on, the plugin logs every player's boost, the followed pro's car, the ball and the camera, the replay frame shown, and [every player's car](#how-a-goal-was-scored), on every frame the game draws.
7. When the replay ends, it stops recording and saves the video as `<folders.renders>/<ballchasing_id>.mp4`: at the size and frame rate of `[renderer]` in `settings.toml` (2560x1440 at 60 fps in the example), H.264, with game sound. Then it goes back to the main menu.
   - Next to the video it saves the boost log as `<ballchasing_id>.boost.csv`, with the players in `replay_players` order. The editor draws its HUD from it. See the editor's [boost timeline](../editor/README.md#boost-timeline).
   - It also saves the POV log as `<ballchasing_id>.pov.csv`. The metadata job picks the thumbnail's moment from it. See its [POV timeline](../metadata/README.md#pov-timeline).
   - The times of both logs are counted back from the moment the renderer asked OBS to stop, where the video ends. The start of the recording is not used: OBS reports it late, by its encoder's delay (about 0.3 s).
   - A demolished car stays in a replay, hidden until it respawns. The plugin logs it as out of play.
   - It also saves the replay's goals as `<ballchasing_id>.events.json`, each with its scorer and its time in the video. Shorts are cut from them. See [goal events](#goal-events).
8. Records the video, its two logs and its events file in `match_files`, for the [cleaner](../cleaner/README.md). Sets the match to `rendered` and stores every player of the replay in `replay_players`, with the names the game shows, the followed pro marked as the POV, and each one's ballchasing account, from the stats the downloader stored, so the texts can give them the name the scraper's list gives them. The editor puts them in its intro. In the same transaction it saves the goals in the DB, for the shorts (see [goal events](#goal-events)).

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

The goals never fail a render. If they can't be trusted, the events file says why, and the match gives no shorts: its full video goes on.

If the job is killed mid-run, the DB rolls the claim back. Leftover partial files in `<folders.renders>/.partial` are deleted at the next start.

## Goal events

The plugin reads the replay's goals as its header lists them, when it loads it: for each goal, the replay frame it was scored on and the scorer's name and team. The header names no account. While the replay plays, the plugin's frames log records which replay frame each game frame showed, and when. The log starts with a token the renderer sends for that attempt, so an old log never passes for a new recording.

Each goal's time is when the replay first showed its frame, counted back from where the video ends, as the boost and POV logs are. The match clock is never used. A goal frame the game skipped over is timed between the frames around it, if they are at most 50 ms and 3 replay frames apart. Otherwise its time is `unavailable`, never guessed. A goal shown before the recording started, or after it stopped, is `outside_span`. On two test renders, every goal's time was 13 to 30 ms, under one 60 fps frame, before the scoreboard changed in the video.

A goal is credited to the one player of its team with the scorer's exact name, in Unicode's NFC form:

| `match` | The scorer | Credited |
|---|---|---|
| `resolved` | One player of the team has that name | To them. `by_recorded_player` says if they are the followed pro |
| `ambiguous` | Several players of the team have that name | To no one |
| `not_found` | No player of the team has that name | To no one |
| `uncertain_team` | The team is listed with more goals than it scored | To no one |

An own goal may be listed under the team that conceded it, so only the total number of goals must match the score. A team listed with more goals than it scored keeps its goals and their times, but none of them is credited: the list can't tell which one is the own goal. No own goal was seen in the test renders.

The capture is incomplete, with the reason in `capture.problem` and no goals, if:
- the plugin could not read the goals
- the goals don't add up to the final score
- the frames log is missing, from another attempt, malformed, or ends before the recording did
- anything else went wrong building the file, with its traceback on stderr

Zero goals in a 0-0 match is a complete capture.

The renderer also saves the capture in the DB, in the transaction that marks the match `rendered`, from what it got of the goals, not by reading the file back (see the [DB](../db/README.md#goals-and-shorts)):
- the attempt's token as the match's `render_token`, the file's version as `events_version`, and the problem, if any, as `goal_capture_problem`
- each goal of a complete capture as a row of `replay_events`, with its [points](#how-a-goal-was-scored)

If the DB refuses the goals, the match is still `rendered`: the renderer saves none of them, and their problem starts with `Saving the goals failed:`. It prints it as a `Warning:`. The render and the full video go on.

The file is UTF-8 JSON:

| Key | What it holds |
|---|---|
| `version` | `1` |
| `source` | The match ID and ballchasing ID, the replay's file name, the plugin version, the attempt's token, the replay's `record_fps` and `num_frames`, the unix time OBS was asked to stop (`stopped_at`), and the seconds OBS recorded |
| `recorded_player` | The followed pro, as the plugin names them: `key`, `name`, `team`, `platform`, `uid` (SteamID) and `epic_id` |
| `capture` | `complete`, and its `problem` if not |
| `team_scores` | The final score, `blue` and `orange`, or null if the plugin could not read it |
| `goals` | In the order they were scored: `order` from 1, `frame`, `scorer` (the `name` and `team` the replay lists, the `match`, and the credited `player`, or null), `by_recorded_player`, and `time` (`status`: `ok`, `outside_span` or `unavailable`; `seconds_to_end`, negative, only when `ok`; and the `reason` when not) |
| `timing` | How the replay played: the frames log's ticks, the first and last recorded replay frame, the largest gap between game frames, frame skips, backward jumps, the longest pause, and how long the log ran before and after the stop |
| `recorded_player_goals` | The goals `credited` to the followed pro, or null if the capture is incomplete, and the goals `ballchasing` counts for them. The renderer warns if they differ |

## Segments

`segments.py` records only a part of a replay, such as a goal, without playing the rest. The [tops](#tops) use it. The study of [#44](https://github.com/darckronoz/rocketleague-autohighlights/issues/44) tested it on four matches.

`goal_segment` gives the part around a goal, and `record_segment` jumps to it, sets the view, records it and leaves the replay paused, ready for the next one of the same match. The view is a player's (`RocketLeague.view`) or the game's director camera, with no HUD (`RocketLeague.director`). What to know:

- **Times are the replay's own clock** (`replay_seconds` in the plugin's status), never frames. Replays have from about 22 to 119 frames per second, whatever `record_fps` says.
- **The clock skips ahead about 8 s after a goal**, over the goal replay the players saw. The game shows its `REPLAY` overlay 3.01 s after the goal, so a segment should end before that. A jump to a time in that gap never ends, so after 5 s `seek_time` tries 4 s earlier, up to 3 times. The segment is then a bit longer at its start.
- **The plugin pauses the replay on the segment's end.** The video goes on for a moment with a still picture (`Clip.still_seconds`), to trim. A replay that got to its end can't jump anymore, so the plugin also pauses before its last frame.
- **A jump** takes about 0.5 s, forwards or backwards. The game can't finish it while the replay is paused, and it resets the camera.
- **Slow motion** (`Segment.slow`) is at half speed, in as many parts as needed. The renderer sends them all before the segment plays, and the plugin changes the speed itself on the exact times of the clock.
- **The director camera** needs a few seconds of play after a jump to find the action: it can start on an empty corner. So record about 12 s before what is shown, and cut the start. Even then it can show other cars than the scorer's.

## Tops

`render_top.py` records the clips of a "Top 20 goals" video (see the [DB](../db/README.md#tops)). It is a job of its own, with the same setup and exit codes. The [orchestrator](../orchestrator/README.md#top-goals) runs it once a top is due. To run only this part, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job top_record
```

One run records the whole top, about 19 minutes for 20 goals:

1. It takes the unfinished top, or picks the next one if `top.goals_to_pick_from` goals wait. If none is due, it says so and exits with 0, without the game or OBS.
2. It takes the best goal that lacks a clip, and every other one of the same match, so each replay loads once. It downloads the replay from ballchasing again, as the cleaner deleted it, into `<folders.renders>/.partial`, which it empties after each match.
3. It records what each goal lacks, and saves each clip in the DB (`top_clips`) as soon as it is done. A run that stopped goes on from there. A clip whose file is gone is recorded again.
4. It goes on until every goal has its clips. If goals were dropped and none is left to replace them, it records the rest and says how many more it waits for.

| Clip | File in `folders.renders` | What it shows |
|---|---|---|
| Scorer's view | `top<top ID>-<goal ID>-player.mp4`, and its boost log `.boost.csv` | From `top.seconds_before` before the goal, or from the last kickoff if that was later, to 2.9 s after it |
| Slow-motion replay | `top<top ID>-<goal ID>-replay.mp4` | The director camera, without HUD, from `top.replay_seconds_before_hit` before the scorer's last hit to 2.9 s after the goal, but never from before the scorer's view starts. At half speed for `top.slow_seconds_around` before and after the hit, and before and after the goal |

The [editor](../editor/README.md#tops) makes the video of them.

The files hold more than that: the previous play, the camera's run-up, the still picture at the end. They aren't cut. The DB says where to start and stop (`start_to_end`, `stop_to_end`), and where the goal is (`goal_to_end`).

**The scorer's last hit** is their last touch since the previous goal, in the cars log of their view, which plays at normal speed (see [a touch](#how-a-goal-was-scored)). The renderer saves it with that clip, and plans the replay from it. When the hit and the goal are close, their two slow parts are one. If the game missed the hit, the goal stays: its replay counts from the goal, and is slow only around it. The job prints which ones.

**The kickoff** is when the first car moves while the ball waits on the centre spot, in the plugin's cars log. Before each kickoff, nothing moves for about 4 s.

| What went wrong | What happens |
|---|---|
| The replay is gone from ballchasing (404 or 410), or corrupted | Every goal of its match is dropped from the top |
| The replay doesn't have the goal on its saved frame, or its scorer | The goal is dropped |
| The replay didn't load or play, or the goal can't be timed | It counts a try. The goal is dropped after `renderer.max_attempts`. A replay that doesn't load counts one for each of its goals to record |
| The editor could not use a clip | It counted a try and forgot the clip, so it is recorded again. A goal out of tries is dropped |
| `top.max_failed_goals` recordings of this run failed for good: a dropped goal counts one, and so does a match whose goals were all dropped at once, unless its replay is gone from ballchasing | Something else is likely at fault, and dropped goals never come back: it stops with exit code 78, and keeps the clips it recorded |
| The setup, such as the game losing focus (79), less free disk space than `min_free_disk_gb` or than the clips left may take, at 2 GB per minute (78), or ballchasing not answering (75) | Nothing is counted. The next run goes on |

The next best goal takes the place of a dropped one. The matches and videos the goals come from never change.

Its `--check` is the renderer's, and also makes sure that ballchasing accepts the token.

## How a goal was scored

Each goal gets points, for the "Top 20 goals" videos. While a replay plays, the plugin also logs every player's car in `autohighlights_cars.csv`. `goal_shot.py` tells from it, for the scorer's last touch since the previous goal, what the car was on (the ground, a wall or nothing), its height, and the flip resets since it was last on the arena:

- **A reset** is 3 or more wheels on something while none is on the arena, with the ball next to the car. It counts if the scorer touches the ball again after it, or flips into it.
- **A touch** is when either of the game's two counters goes up. Each misses some, and some replays have only one.
- The log must be of a replay played at normal speed. It isn't kept: a match's is about 21 MB.

| The last touch | Points |
|---|---|
| On the ground, or on a wall at any height | 1 |
| In the air, lower than `min_aerial_height` (300 units in the example) | 1 |
| In the air, from that height | 2 |
| In the air after flip resets, at any height | 2, and 1 more for each reset |

The job saves them with each goal in `replay_events`, never in the events file (see the [DB](../db/README.md#each-matchs-goals)). A goal has a problem instead of points, and can't be in a top, if:
- its scorer isn't known (see [goal events](#goal-events))
- the log has no touch of theirs since the previous goal
- the log is missing, malformed, or ends before the recording did, as one left from an earlier render does
- anything else went wrong scoring the goals, with its traceback on stderr

The job prints it as a `Warning:`. The goals, their times, the shorts and the full video aren't affected.

The game's own flags for jumps and flips don't change in a replay, so they are of no use.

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

Finding the player in a replay, the timing of the boost, POV and frames logs, the goal events, the commands to the game, the segments, the tops and how a goal was scored have unit tests:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
