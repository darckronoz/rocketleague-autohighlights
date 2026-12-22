# Scraper

One-shot job that finds the replays of new videos on ballchasing.com. Each video joins several matches of **one player of the list** in `players`, all of one playlist: 2 to 4 of them that last 10 to 15 minutes together, in the example. The job only makes a video once its player has enough replays for a whole one. It saves the others in the DB, with their download URL, so a later run can use them. It does not download replay files: that is the [downloader](../downloader/README.md)'s job, and it only takes the replays of a video.

The orchestrator says how many videos it needs, in `SCRAPE_COUNT`. On each run the job:

1. Finds another match for each video that lost one (see [below](#a-video-that-lost-a-match)). Those videos count toward the ones asked for.
2. Reads ballchasing's list of each listed player's replays of the `playlists`, played since `since`, newest first, back to `days_back` days ago (7 in the example). It saves each new one as a `pending` match. Then it makes videos of the replays of those days that no video uses yet, a playlist at a time, in the order of `playlists`.
3. If those are not enough, reads the rest of each player's list, back to `since`, and saves those replays too. Then it makes videos of every unused replay since `since`, a playlist at a time again, including the ones that earlier runs saved.
4. Prints each video with its playlist and its matches, how many replays it saved, how many wait for more of the same player, and how many videos it found, then exits.

So the order is, with `playlists = ["private", "ranked-doubles"]`: private matches of the last days, ranked doubles of the last days, then private matches since `since`, then ranked doubles since `since`. The next one is only tried when more videos are needed, so a player can get several videos in a row from the first.

If it finds fewer videos than asked for, the last line says why, such as `Found the replays of 2 of 5 videos: no other listed player has 2 to 4 unused private or ranked-doubles replays since 2026-01-01 that last 10 to 15 minutes together.` It exits without error.

## What ballchasing is asked for

One request per page of each listed player's list: their account as `player-id`, each playlist of `playlists`, `replay-date-after` at midnight UTC of `since`, newest first, 200 replays a page. It doesn't ask for `pro`, nor for a season. It waits at least 0.5 s between two requests: ballchasing's free tier takes 2 calls a second and 500 an hour. A run that finds its videos in the last days asks for about one page per player, 13 in the example. A run that needs the older replays reads every page of every list, and a video that lost a match every page of its own player's.

A saved replay has its playlist, as ballchasing gives it, its duration, its date, its season, its download URL (`https://ballchasing.com/api/replays/<id>/file`), the account of every player as `platform:id`, and its pro players, each with their name, platform and platform ID, team, whether they were MVP and whether their team won. These are left out:

- replays shorter than `min_match_seconds` (120 in the example), such as a match a team forfeits at the start
- private replays that aren't exactly 3 against 3 players, all with a platform ID: 1v1s, 2v2s, and lobbies with extra players
- pro players without a platform ID, as the renderer could not find them in the replay, and replays with no other pro player

A pro player is one ballchasing tags as pro, or a player of the list, tagged or not: the renderer finds the video's player among them. A game two listed players played comes in both their lists, and is saved once.

## How a video is chosen

The rules are in `[scraper]` in `settings.toml`, and the code in `grouping.py`:

- **The replays it may use.** Played since `since`, at least `min_match_seconds` long, of one of `playlists`, with a listed player in them, and not used by a video. A private one also needs all its 6 players' accounts. Replays saved before 2026-12-22 have none, so only their ranked ones can be used. The replays of other players that earlier runs saved stay in the DB, and are never used.
- **The player.** The listed players take turns. Those who never had a video go first, in the order of `players`. Then the one whose latest video is the oldest, by when the scraper made it, leaving out the videos that failed. A player who gets a video goes to the back, so each player gets one before any of them gets a second, and the next run starts with someone else.
- **The playlist.** A video never mixes playlists. A **private** video is one matchup: all its matches have the same 6 players, on either team, and were played within 12 hours of each other. The matches of any other playlist, such as `ranked-doubles`, may be any of the player's.
- **The replays.** 2 to 4 (`min_matches`, `max_matches`) whose durations add up to 10 to 15 minutes (`min_video_minutes`, `max_video_minutes`). It takes the choice with the newest replays, then the one with the fewest, which leaves more for other videos. It looks at the player's 20 newest, and for a private video at the 20 newest of each 12 hours of a matchup, so an older matchup still makes a video when the newest can't.
- **The length.** The limit counts the end card: the replays add up to at most 14:45, so no video passes 15:00.
- **Never twice.** A replay goes in one video only, even with several listed players in it. Two uploads of one game count as one: those that share its `rocket_league_id`, and those with the same players played closer together than the shorter one lasts, as the same players can't be in two games at once. A tournament's referee can upload each game twice, with two IDs, a second apart.

The video's player is stored with the name they had in its newest match. The logs show the name of the list, and so do the titles, descriptions, thumbnails and shorts, for every listed player in them, so a pro who plays under an alias still shows under their own name (see the metadata job's [name](../metadata/README.md#the-name)).

`playlists` takes only `private` and `ranked-doubles`: the texts and the intro say only what is true of these (see the metadata job's [kinds](../metadata/README.md#what-is-true-of-each-kind)).

## A video that lost a match

When a job can't process a match, the match is set to `failed` and its video to `incomplete`. The next run of the scraper:

1. adds other unused replays of the same player and playlist, since `since`, so the video follows the rules again, and prints `Repaired:`. A private video only gets matches of its own matchup, within 12 hours of the others.
2. without any that fit, lets the video go on with the matches it has, if they still follow the rules. A video whose player is no longer in `players`, or whose playlist is no longer in `playlists`, gets no other match, and goes on the same way.
3. otherwise lets its matches go, for another video, and prints `Dropped:`. Their files are deleted by the [cleaner](../cleaner/README.md), and downloaded again if a video uses them.

A match the video already has is not downloaded or rendered again.

## Failures

The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)). The replays saved and the videos made before the error stay in the DB.

- **75** (temporary): ballchasing or the network is down, a timeout, HTTP 429 or 5xx. The [orchestrator](../orchestrator/README.md) runs it again after a wait.
- **78** (setup): an invalid token or another HTTP error, a missing or invalid setting, a DB error.
- **1**: anything unexpected, such as a reply from ballchasing in a shape it doesn't know.

## Setup

1. Fill in `BALLCHASING_API_TOKEN` and the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`), and `[scraper]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)). A wrong `players`, `playlists` or `since` stops the job with code 78, and says what is wrong.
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
