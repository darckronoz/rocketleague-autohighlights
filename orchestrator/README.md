# Orchestrator

Runs the pipeline's jobs in order, so you start one command instead of each job. So far it covers the first call: it makes sure the DB is up, then runs the scraper, which registers new pro replays as `ready` matches for the downloader. The other jobs still run by hand. The root [README](../README.md) lists what comes next.

It runs on **Windows**, with Windows Python, like the [renderer](../renderer/README.md), which it will also start: the renderer drives Rocket League and OBS on the same PC. It starts the Docker jobs with `docker compose`, from each job's folder, as their READMEs do.

On each run it:

1. Starts the DB if it is down (`docker compose up --detach --wait db` in `db/`) and waits until it is healthy.
2. Applies the pending migrations (`docker compose run --rm migrate` in `db/`).
3. Rebuilds the [scraper](../scraper/README.md)'s image, so it runs the current code, and runs it once. The scraper registers up to `SCRAPE_COUNT` (default 5) new replays. If ballchasing has fewer, it registers those, and the run still succeeds.

It stops at the first step that fails, and exits with code 1. Every step is safe to run again, so the next run starts over from step 1.

Each run does these steps once and exits. To run it on a schedule, start it from Windows Task Scheduler.

## Logs

Everything a run prints, its own lines and each job's output, goes to the console and is appended to `<LOGS_HOST_DIR>/orchestrator-<YYYY-MM-DD>.log`, the file of the day the run started. Each line starts with the time, and each job's lines with the job's name:

```
2026-12-05 16:06:35 Run started.
2026-12-05 16:06:35 Starting the DB.
2026-12-05 16:06:35 [db]  Container autohighlights-db-db-1 Healthy
2026-12-05 16:06:35 Applying the DB migrations.
2026-12-05 16:06:37 Scraping new replays.
2026-12-05 16:06:47 [scraper] Registered: 5 new replays.
2026-12-05 16:06:47 Run finished in 0:00:13.
```

`LOGS_HOST_DIR` defaults to `data/logs` at the repo root, which is ignored by git. Log files are never deleted.

Job images are built with `--quiet-build`. A build that fails still prints its error and the line of the `Dockerfile` that failed, but not that line's output. To see it, run the job by hand as its README says.

## Failures

| What went wrong | What happens |
|---|---|
| A step fails: the DB doesn't get healthy, a migration fails, or the scraper fails (ballchasing or the DB can't be reached, `SCRAPE_COUNT` is invalid) | `Run stopped: <step> exited with code <n>.` The steps after it don't run, and the run exits with code 1. The step's own output, above that line, says why. |
| Docker Desktop is not running | The DB step fails as above, with Docker's error in the log. Start Docker Desktop and run it again. |
| `docker` is not on the PATH | `Run stopped: could not run docker: ...`, and exit code 1. |
| The log folder can't be created or written | It exits with code 1 before running any step. |
| Ctrl+C | `Run interrupted.`, and exit code 130. |

## Setup

Once per PC:

1. **Python.** Install Python 3.13 or newer for Windows. Then, from the `orchestrator` folder:

   ```powershell
   py -m venv .venv-win
   .venv-win\Scripts\pip install -r requirements.txt -e ..\common
   ```

2. **Docker Desktop**, with `docker` on the PATH.
3. **`.env`.** Fill in the `.env` file at the repo root (see `.env.example`). The steps so far need `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables. `SCRAPE_COUNT` sets how many new replays each run registers. `LOGS_HOST_DIR` sets where the logs go: absolute, or relative to the `orchestrator` folder, like the other `*_HOST_DIR` folders.

## Run

Start Docker Desktop. Then, from the `orchestrator` folder, in PowerShell or cmd:

```powershell
.venv-win\Scripts\python run_pipeline.py
```

## Tests

The tests run small Python commands in place of the jobs, so they need neither Docker nor the DB. From the `orchestrator` folder:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
