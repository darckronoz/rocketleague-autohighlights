# Orchestrator

Runs the whole pipeline, so you start one command instead of each job. A run cleans the files of the uploaded and failed matches, scrapes new replays, then takes a batch of matches through every job, from download to upload, and cleans again.

It runs on **Windows**, with Windows Python, because it also starts the [renderer](../renderer/README.md), which drives Rocket League and OBS on the same PC. It starts the Docker jobs with `docker compose`, from each job's folder, as their READMEs do.

On each run it:

1. Starts the DB if it is down (`docker compose up --detach --wait db` in `db/`), waits until it is healthy, and applies the pending migrations.
2. Makes sure no other orchestrator run is in progress. If one is, it logs it and exits without running any job.
3. Cleans up what earlier runs left, with the same two steps it runs at the end (7 and 8): the uploader marks `uploaded` the earlier videos YouTube has finished processing, then the cleaner deletes their files. So the last batch's files are gone before the new batch is rendered.
4. If earlier runs set matches aside until you fix what their render needs, asks you whether to put them back in line. See [When it needs you](#when-it-needs-you).
5. Runs the [scraper](../scraper/README.md), which registers up to `SCRAPE_COUNT` (default 5) new replays as `ready`. If it registers none, the pop-up at the end tells you. If no match waits for any stage either, the run ends here, with `Nothing waits for any stage.`
6. Takes up to `BATCH_SIZE` (default 5) matches through each stage. Each stage runs its job once per match, one match at a time, and moves to the next stage once `BATCH_SIZE` matches got through it or no match waits for it:

   | Stage | Job | Takes the oldest match that is |
   |---|---|---|
   | Download | [downloader](../downloader/README.md) | `ready` |
   | Render | [renderer](../renderer/README.md) | `downloaded` |
   | Edit | [editor](../editor/README.md) | `rendered` |
   | Thumbnail and title | [metadata](../metadata/README.md) | `edited`, without a title |
   | Upload | [uploader](../uploader/README.md) | `edited`, with a title, not uploaded yet |

   Each upload goes public at the next free slot in `UPLOAD_SLOTS` (see the uploader's README). Once YouTube takes no more uploads, the upload stage is skipped for the rest of the run.
7. Runs the uploader once more if videos wait on YouTube's processing and none waits to be uploaded, so it has nothing to upload. It marks `uploaded` the videos YouTube has finished processing. This step is skipped while uploads are paused.
8. Runs the [cleaner](../cleaner/README.md), which deletes the files of every `uploaded` match, and of every `failed` match. A failed match keeps its status and its error.
9. Logs a summary: how many matches each stage got through, each match that failed with its error, each match set aside for you with why, each warning, and why uploads were paused.
10. If something needs you, shows it in a pop-up. See [When it needs you](#when-it-needs-you).

Each Docker job rebuilds its image before it runs, so it runs the current code.

Each run does these steps once and exits. To run it on a schedule, start it from Windows Task Scheduler, with **Run only when user is logged on** (see [When it needs you](#when-it-needs-you)).

### How it follows the jobs

A job takes the oldest match waiting for it, and the orchestrator can't choose another. Before each run of a job, the orchestrator reads from the DB which match the job will take. After the run it reads that match again:

- **The match moved on**: it is `downloaded`, `rendered` or `edited`, it got its title, or its video and thumbnail are on YouTube. It counts toward the batch.
- **The job set it to `failed`**: the match itself is at fault, such as a replay gone from ballchasing or no hit for a thumbnail. It counts toward the batch, and the stage goes on with the next match. A batch can end with fewer videos.
- **The renderer counted a failed attempt**: the renderer takes the same match again, and sets it to `failed` on its 3rd attempt. A retry doesn't count toward the batch.
- **Nothing changed**: the job's [exit code](../common/README.md#exit-codes) says why, and the last line it printed says what went wrong:

  | Exit code | What it means | What the orchestrator does |
  |---|---|---|
  | 75, temporary | The network, a timeout, ballchasing or YouTube down, headless Chromium or ffmpeg that crashed | Runs the job again after 30 s, then 1 min, then 2 min. It takes the same match. If the 4th try fails too, the run stops. |
  | 79, needs you | The renderer lost the game's focus, or Rocket League, BakkesMod or OBS is not ready | Asks you what to do. See [When it needs you](#when-it-needs-you). |
  | 76, YouTube limit | YouTube's daily quota is used up, or the channel reached its upload or thumbnail limit | Pauses uploads for the rest of the run. The videos stay `edited`, and the next run uploads them. The other stages and the cleaner still run. |
  | Any other: 78 (setup), 1 (unexpected) | A setting, a token, the sign-in, a missing file, a full disk, a bug | Stops the run: the setup is at fault, not the match, and the next match would fail the same way. |

The scraper, the cleaner and the uploader's check of YouTube's processing don't take one match, but follow the same rule: a temporary failure is tried again after the same waits, and any other failure stops the run.

Each stage starts with the oldest match waiting for it, so matches left behind by a run that stopped go first.

Don't run the jobs by hand while the orchestrator runs: a job could take the match the orchestrator expects, and the run would stop.

### When it needs you

The orchestrator reaches you with Windows pop-ups. A question waits **5 minutes** for an answer. Without one, the run goes on as described below, so a run that nobody watches, overnight for example, never gets stuck.

**The renderer needs you.** Rocket League lost focus, or the game, BakkesMod or OBS is closed, crashed or not ready. A pop-up, in front of every window, names the match and the problem. Fix it, then choose:

- **Try Again**: the renderer renders the match again from the start. It asks again each time the problem comes back.
- **Continue**, or no answer within 5 minutes: the match is set aside with the status `waiting_for_user`, and its `error` says why. The render stage ends there, and the other `downloaded` matches wait for the next run. The rest of the run goes on, for the matches already rendered.
- **Cancel**: the run stops.

**Matches waiting for you.** At the start of the next run, after the clean-up, one pop-up lists the matches set aside. **Yes** puts them back in line, in the status they were set aside in, ahead of newer matches. **No**, or no answer within 5 minutes, leaves them waiting, and the next run asks again. A waiting match keeps its files: the cleaner doesn't touch it.

**At the end of the run**, if something needs you, one pop-up lists it, with the path of the log:

- why the run stopped
- the scraper added no matches
- uploads were paused, and why
- matches set aside for you
- warnings, such as a video that went public with a thumbnail YouTube picked, because YouTube refused the one the metadata job made

This pop-up doesn't hold the run, and it is not in front of other windows, so it never takes the focus from Rocket League. It stays until you close it. Ctrl+C shows no pop-up.

The pop-ups show on the desktop the orchestrator runs on. If you start it from Windows Task Scheduler, choose **Run only when user is logged on**: a task that runs whether you are logged on or not runs out of sight, without the pop-ups, and the renderer can't drive the game there either.

### Files on disk

The uploader marks a match `uploaded` only once YouTube has processed its video, which takes a few minutes after the upload. The run doesn't wait for that, so the batch it uploads is usually cleaned at the start of the next run, before its scraper. About one batch's files stay on disk between runs, and up to two during a run: about 1.3 to 1.5 GB per minute of replay, for the render and the edited video. The renderer needs 20 GB free to start.

## Logs

Everything a run prints, its own lines and each job's output, goes to the console and is appended to `<LOGS_HOST_DIR>/orchestrator-<YYYY-MM-DD>.log`, the file of the day the run started. Each line starts with the time, and each job's lines with the job's name:

```
2026-12-08 09:00:00 Run started.
2026-12-08 09:00:00 Starting the DB.
2026-12-08 09:00:01 [db]  Container autohighlights-db-db-1 Healthy
2026-12-08 09:00:01 Applying the DB migrations.
2026-12-08 09:00:03 Checking which uploaded videos YouTube finished processing.
2026-12-08 09:00:09 [uploader] Uploaded: 6f0e2d4a-8b1c-4e7f-a3d5-9c2b7e1f4a60 (https://youtu.be/Xk3pQ9vR2aT): YouTube finished processing it.
...
2026-12-08 09:00:10 Cleaning the files of the uploaded and failed matches.
...
2026-12-08 09:00:14 [cleaner] Cleaned:  5 uploaded matches, 31.20 GB freed
2026-12-08 09:00:14 Scraping new replays.
2026-12-08 09:00:23 [scraper] Registered: 5 new replays.
2026-12-08 09:00:23 Downloading match 1 of 5: 31a25a88-5ff3-40dd-bb59-504764eed4e3.
2026-12-08 09:00:27 [downloader] Match:    31a25a88-5ff3-40dd-bb59-504764eed4e3
2026-12-08 09:00:27 Downloaded: 31a25a88-5ff3-40dd-bb59-504764eed4e3.
...
2026-12-08 09:01:13 Rendering match 1 of 5: 31a25a88-5ff3-40dd-bb59-504764eed4e3.
...
2026-12-08 11:20:30 Checking which uploaded videos YouTube finished processing.
2026-12-08 11:20:36 [uploader] Waiting:  31a25a88-5ff3-40dd-bb59-504764eed4e3 (https://youtu.be/Lm7tV2cW8qE): YouTube is still processing it.
...
2026-12-08 11:20:40 Cleaning the files of the uploaded and failed matches.
2026-12-08 11:20:44 [cleaner] No uploaded or failed matches to clean.
2026-12-08 11:20:44 Summary:
2026-12-08 11:20:44   Downloaded: 5.
2026-12-08 11:20:44   Rendered: 4, 1 failed.
2026-12-08 11:20:44   Edited: 4.
2026-12-08 11:20:44   Thumbnail and title made: 4.
2026-12-08 11:20:44   Uploaded: 4.
2026-12-08 11:20:44   Failed in the renderer: 9c1d0b7e-4a2f-4c8e-9d3b-2f6a1e5c7b90: Render rejected: Rocket League reports the replay file as corrupted.
2026-12-08 11:20:44 Run finished in 2:20:44.
```

`LOGS_HOST_DIR` defaults to `data/logs` at the repo root, which is ignored by git. Log files are never deleted.

Job images are built with `--quiet-build`. A build that fails still prints its error and the line of the `Dockerfile` that failed, but not that line's output. To see it, run the job by hand as its README says.

## Failures

A run that gets through every step exits with code 0, even if some matches failed or were set aside for you, the scraper added nothing, or uploads were paused: the summary and the pop-up at the end list them, and each failed match's error is also in its `error` column. A run that stops logs the summary of what it did, shows why in the pop-up, and exits with code 1. Every step is safe to run again, so the next run picks up where this one stopped.

| What went wrong | What happens |
|---|---|
| A job sets its match to `failed` | `Failed: <match>: <error>`. The stage goes on with the next match. |
| A job fails with a temporary error (75): ballchasing or YouTube can't be reached, a timeout | `Trying the <job> again in 30 s (retry 1 of 3): it failed with a temporary error: <its last line>`, then 1 min, then 2 min. If the 4th try fails too: `Run stopped: <job> failed with a temporary error 4 times in a row: <its last line>`. The match stays where it was, for the next run. |
| The renderer needs you (79): Rocket League or OBS is closed, the game lost focus | A pop-up asks you. See [When it needs you](#when-it-needs-you). If you choose Cancel: `Run stopped: you chose to stop it when the renderer needed you for match <match>: <reason>`. |
| YouTube takes no more uploads (76): the daily quota, the channel's upload or thumbnail limit | `Uploads paused for this run: <reason> The videos stay edited, and the next run uploads them.` The upload stage and the last check of YouTube's processing are skipped. The cleaner still runs. |
| A job exits with any other code without changing its match: a setting is wrong, the token or the sign-in is refused, a file is missing, the disk is full, an unexpected error | `Run stopped: <job> exited with code <n> and match <match> is still <status>: <its last line>`. The match stays where it was, for the next run. |
| A step fails: the DB doesn't get healthy, a migration fails, the scraper or the cleaner fails other than temporarily | `Run stopped: <step> exited with code <n>: <its last line>`. The steps after it don't run: a cleaner that fails at the start stops the run before the scraper. |
| The uploader's check, at the start or at the end of the run, fails other than temporarily without changing any video: the YouTube sign-in is refused | `Run stopped: uploader exited with code <n>: <its last line>`. The steps after it don't run, the cleaner included. |
| The scraper adds no matches | The pop-up at the end says so, with the scraper's last line. If no match waits for any stage either, the run ends after the scraper. Exit code 0. |
| The DB can't be read | `Run stopped: DB error: ...` |
| `BATCH_SIZE` is not a whole number of 1 or more | `Run stopped: Invalid BATCH_SIZE: ...`, before any step runs. |
| Docker Desktop is not running | The DB step fails, with Docker's error in the log. Start Docker Desktop and run it again. |
| `docker`, or the renderer's `.venv-win` Python, is missing | `Run stopped: could not run <command>: ...` |
| Another orchestrator run is in progress | `Another orchestrator run is in progress, so this one leaves the jobs to it.` Exit code 0. |
| `POSTGRES_HOST_PORT` is not set | It exits with code 1 before running any step, with the message on the console. |
| The log folder can't be created or written | It exits with code 1 before running any step. |
| The pop-up at the end can't be shown | `Could not show what needs you in a pop-up: ...`. The run's exit code doesn't change. |
| Ctrl+C | The summary, `Run interrupted.`, and exit code 130, without a pop-up. The job that was running stops too. Its match stays where it was, as each job's README describes for a killed run. |

## Setup

Once per PC:

1. **Python.** Install Python 3.13 or newer for Windows. Then, from the `orchestrator` folder:

   ```powershell
   py -m venv .venv-win
   .venv-win\Scripts\pip install -r requirements.txt -e ..\common
   ```

2. **Docker Desktop**, with `docker` on the PATH.
3. **The jobs.** Set up each job as its README says, in particular:
   - The [renderer](../renderer/README.md#setup): its `.venv-win`, Rocket League with BakkesMod and the AutoHighlights plugin, and OBS. The orchestrator runs it with `renderer\.venv-win\Scripts\python.exe`.
   - The [metadata job](../metadata/README.md#setup)'s SSL badge, `ssl.png` in `ASSETS_HOST_DIR`.
   - The [uploader](../uploader/README.md#setup)'s Google Cloud project and YouTube sign-in.
4. **`.env`.** Fill in the `.env` file at the repo root (see `.env.example`), as the jobs' READMEs say. Then:
   - `BATCH_SIZE` sets how many matches each run takes through each job. It defaults to 5.
   - `SCRAPE_COUNT` sets how many new replays each run registers.
   - The orchestrator reads the DB at `127.0.0.1:${POSTGRES_HOST_PORT}`, like the renderer.
   - `LOGS_HOST_DIR` sets where the logs go: absolute, or relative to the `orchestrator` folder, like the other `*_HOST_DIR` folders.

## Run

1. Start Docker Desktop.
2. Open OBS, then Rocket League with BakkesMod injected, and stay at the main menu.
3. From the `orchestrator` folder, in PowerShell or cmd:

   ```powershell
   .venv-win\Scripts\python run_pipeline.py
   ```

**Leave the PC alone during the render stage.** The renderer brings Rocket League to the foreground for each replay. If the game loses focus, the render stops, and a pop-up asks you what to do (see [When it needs you](#when-it-needs-you)). The other stages don't need the game.

## Tests

The tests run small Python commands, or fake jobs on an in-memory matches table, in place of the jobs, and answer the pop-ups' questions with fakes. So they need neither Docker, the game nor the DB, and show no pop-up. From the `orchestrator` folder:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
