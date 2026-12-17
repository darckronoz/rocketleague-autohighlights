# Scraper

One-shot job that finds the replays of new videos on ballchasing.com. Each video joins several matches of **one pro player**, all from the current season: 2 to 4 of them that last 10 to 15 minutes together, in the example. The job only makes a video once its player has enough replays for a whole one. It saves the others in the DB, with their download URL, so a later run can use them. It does not download replay files: that is the [downloader](../downloader/README.md)'s job, and it only takes the replays of a video.

The orchestrator says how many videos it needs, in `SCRAPE_COUNT`. On each run the job:

1. Finds another match for each video that lost one (see [below](#a-video-that-lost-a-match)). Those videos count toward the ones asked for.
2. Reads ballchasing's list of the replays of `playlist` with at least one **pro player**, newest first, back to `days_back` days ago (7 in the example). It saves each new one as a `pending` match. Then it makes videos of the replays of those days that no video uses yet.
3. If those are not enough, reads the rest of the current season's replays and saves them too. Then it makes videos of every unused replay of the season, including the ones that earlier runs saved. The current season is the one of the newest replay in the list, and the job stops reading at the first replay of an older one.
4. Prints each video with its matches, how many replays it saved, how many wait for more of the same player, and how many videos it found, then exits.

If it finds fewer videos than asked for, the last line says why, such as `Found the replays of 2 of 5 videos: no other player has 2 to 4 unused ranked-doubles replays of this season that last 10 to 15 minutes together.` It exits without error.

A saved replay has its duration, its date, its season, its download URL (`https://ballchasing.com/api/replays/<id>/file`) and its pro players, each with their name, platform and platform ID, team, whether they were MVP and whether their team won. These are left out:

- replays shorter than `min_match_seconds` (120 in the example), such as a match a team forfeits at the start
- pro players without a platform ID, as the renderer could not find them in the replay, and replays with no other pro player

"Pro player" is ballchasing's own tag. The job doesn't check the rank, as ballchasing has had none for new replays since about May 2026.

## How a video is chosen

The rules are in `[scraper]` in `settings.toml`, and the code in `grouping.py`:

- **The player.** The one with the newest unused replay goes first. Each player gets one video before any of them gets a second, so a run varies as much as the replays allow. A player can have several videos.
- **The replays.** 2 to 4 (`min_matches`, `max_matches`) whose durations add up to 10 to 15 minutes (`min_video_minutes`, `max_video_minutes`). It takes the choice with the newest replays, then the one with the fewest, which leaves more for other videos. It looks at the player's 20 newest.
- **The length.** The limit counts the end card: the replays add up to at most 14:45, so no video passes 15:00.
- **Never twice.** A replay goes in one video only, even with several pros in it. Two uploads of the same game count as one, by its `rocket_league_id`.

## A video that lost a match

When a job can't process a match, the match is set to `failed` and its video to `incomplete`. The next run of the scraper:

1. adds other unused replays of the same player, from the whole season, so the video follows the rules again, and prints `Repaired:`
2. without any that fit, lets the video go on with the matches it has, if they still follow the rules
3. otherwise lets its matches go, for another video, and prints `Dropped:`. Their files are deleted by the [cleaner](../cleaner/README.md), and downloaded again if a video uses them.

A match the video already has is not downloaded or rendered again.

## Failures

The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)). The replays saved and the videos made before the error stay in the DB.

- **75** (temporary): ballchasing or the network is down, a timeout, HTTP 429 or 5xx. The [orchestrator](../orchestrator/README.md) runs it again after a wait.
- **78** (setup): an invalid token or another HTTP error, a missing or invalid setting, a DB error.
- **1**: anything unexpected, such as a reply from ballchasing in a shape it doesn't know.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`), and `[scraper]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)).
2. The orchestrator starts the DB (see `db/README.md`) before it runs the scraper, which joins its `autohighlights` network.

## Run

The [orchestrator](../orchestrator/README.md) runs it, after making sure the DB is up and cleaning up what earlier runs left, and asks it for the videos its batch needs. `--count` is how many videos to find the replays of. To run it by itself, from the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job scraper --count 5
```

The count, `SCRAPE_COUNT`, must be a whole number of 1 or more. Otherwise the job exits with code 78 (setup) before it reads ballchasing. The [orchestrator](../orchestrator/README.md) sets it for each run, with the job's settings, and the job refuses to run without them.

The image installs the shared [`common`](../common/README.md) package.

## Check

To check the setup without saving any replay, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job scraper --check
```

It reads its settings, connects to the DB and asks ballchasing whether it accepts `BALLCHASING_API_TOKEN`, then prints `Ready:`. It needs no count. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

## Tests

The tests save replays from a made-up ballchasing list into a fake DB, and make videos of them, so they need neither ballchasing nor the DB. From the `scraper` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
