# Orchestrator

Runs the whole pipeline, so you start one command instead of each job. It first makes sure everything is ready, software and settings. You say how many videos you want on YouTube, and the run works in batches until they are there: each batch takes the videos in progress, finds the replays of new ones to fill up, takes them through every job, from download to upload, and cleans the files that are no longer needed. Each video joins 2 to 4 matches of one player of the scraper's list, all of one playlist, 10 to 15 minutes in all (see the [scraper](../scraper/README.md), which chooses them).

It runs on **Windows**, with Windows Python, because it also starts the [renderer](../renderer/README.md), which drives Rocket League and OBS on the same PC. It starts the Docker jobs with `docker compose`, from each job's folder.

It is the only way to run the jobs: each job takes its settings from it, and refuses to run without them. Developers can run one job by itself through it (see [One job](#one-job)).

A local page shows where a run is, lets you edit every setting, and starts a run (see [UI](#ui)).

On each run it:

1. Reads `settings.toml` and makes sure every setting is there and valid (see [Settings](#settings)).
2. Makes sure Docker is running (`docker version`).
3. Starts the DB if it is down (`docker compose up --detach --wait db` in `db/`), waits until it is healthy, and applies the pending migrations.
4. Makes sure no other orchestrator run is in progress. If one is, it logs it and exits without running any job.
5. Starts the [LLM](../llm/README.md) that writes the titles and descriptions, and downloads its model if it isn't there yet. If it can't, the run goes on without it. Then makes sure each job is ready: it runs each job's own check of its settings and of what it uses, such as ballchasing, YouTube, Rocket League and OBS. If anything is not ready, the run doesn't start. See [Ready to run](#ready-to-run).
6. With `shorts.enabled`, gives the shorts that earlier runs left their packages (see [Shorts](#shorts)). Then cleans up what earlier runs left, with the same two steps it runs after each batch (11 and 12): the uploader marks `uploaded` the earlier videos YouTube has finished processing, then the cleaner deletes their files. So the last batch's files are gone before the new batch is rendered.
7. If earlier runs set videos aside until you fix what a render needs, asks you whether to put them back in line. See [When it needs you](#when-it-needs-you).
8. With `top.enabled`, makes the "Top 20 goals" video that is due, if any, before the batch (see [Top goals](#top-goals)). It counts as a video. Then works out the next batch: as many videos as are still to make, up to `run.batch_size`. It logs `Batch <n>: <made> of <N> videos on YouTube so far.` The videos in progress fill the batch first (see [How many videos](#how-many-videos)).
9. If the videos in progress don't fill the batch, runs the [scraper](../scraper/README.md) and asks it for the rest. It first finds another match for each video that lost one, then the replays of new videos, whose matches become `ready`. If it finds fewer, no listed player has enough replays for another video for now: the run asks it for no more, except to repair a video that loses a match later, and finishes the videos it has. Once there is no video to work on, the run ends with `Nothing waits for any stage.`
10. Takes the batch through the stages. The first two run their job once per match, and the others once per video. A stage ends once no video of the batch waits for it:

   | Stage | Job | Takes the next |
   |---|---|---|
   | Download | [downloader](../downloader/README.md) | `ready` match |
   | Render | [renderer](../renderer/README.md) | `downloaded` match |
   | Edit | [editor](../editor/README.md) | video whose matches are all `rendered` |
   | Thumbnail and title | [metadata](../metadata/README.md) | `edited` video without a title |
   | Upload | [uploader](../uploader/README.md) | `edited` video with a title, not uploaded yet |

   With `shorts.enabled`, the editor makes each video's shorts before the video, and the rendered shorts get their packages just before the upload stage, even if it is skipped. The ready ones are uploaded after each video (see [Shorts](#shorts)).

   Each upload goes public at the next free slot in `uploader.slots` (see the uploader's README). Once YouTube takes no more uploads, the upload stage is skipped for the rest of the run.
11. Runs the uploader once more if videos, shorts or tops wait on YouTube's processing and no video waits to be uploaded, so it has nothing to upload. It marks `uploaded` those YouTube has finished processing. This step is skipped while uploads are paused. A video of this run that YouTube could not process stops counting toward the videos, so a later batch makes another.
12. Runs the [cleaner](../cleaner/README.md), which deletes the files of every `uploaded` and every `failed` video, and of the matches that no video uses. What failed keeps its status and its error.
13. Goes back to step 8 until the videos asked for are on YouTube. It starts no more batches once a batch set a video aside for you or paused uploads, and it stops if the renderer failed too many matches (see [How it follows the jobs](#how-it-follows-the-jobs)). Then it logs `Videos on YouTube: <made> of <N>.`
14. Logs a summary: how many matches or videos each stage got through in the whole run, each one that failed with its error, each video set aside for you with why, each warning, and why uploads were paused. Then the shorts, on a line of their own, the tops on YouTube, and how many goals wait for the next one.
15. If something needs you, shows it in a pop-up. See [When it needs you](#when-it-needs-you).

Each Docker job rebuilds its image before it runs, so it runs the current code.

Each run goes through these steps and exits. To run it on a schedule, start it from Windows Task Scheduler, with `--videos N` as its argument, or `run.video_count` in `settings.toml`, and with **Run only when user is logged on** (see [When it needs you](#when-it-needs-you)).

### Ready to run

A run only starts once everything it needs is ready, so it doesn't find a problem hours in, such as a YouTube sign-in that no longer works after a batch of renders. Before it takes any match, it makes sure of:

- the settings: every one in `settings.toml`, and `--videos`. It lists each one that is missing, unknown or invalid, and each key left in `.env` that `settings.toml` replaced (see [Settings](#settings)).
- Docker: it is running.
- the DB: it starts, and its migrations apply.
- the LLM: Ollama starts, and has the model of `metadata.llm.model`. This is the only one a run goes on without: it logs a `Warning:`, which the pop-up at the end shows too, and the titles and descriptions come from the phrases in `settings.toml` (see [metadata](../metadata/README.md#when-it-writes-nothing-usable)). `--check` lists it as not ready, so you can fix it first.
- each job: the run starts it with `--check`, in the order of the pipeline. The job reads the settings the run passes it, connects to the DB and reaches what it uses, as it does before it takes any work, then exits without taking any:

  | Job | It also makes sure that |
  |---|---|
  | [scraper](../scraper/README.md#check), [downloader](../downloader/README.md#check) | ballchasing accepts `BALLCHASING_API_TOKEN` |
  | [renderer](../renderer/README.md#check) | the renders folder has `renderer.min_free_disk_gb` free, BakkesMod rcon takes its password, Rocket League runs the version of the AutoHighlights plugin the renderer needs, and OBS is open, isn't recording, has the `autohighlights` profile with its output settings, and finds the game window. To check OBS, it switches OBS to that profile and scene collection, as a render does |
  | [editor](../editor/README.md#check) | its image builds, with ffmpeg and Chromium |
  | [metadata](../metadata/README.md#check) | `ssl.png` is a valid SSL badge |
  | [uploader](../uploader/README.md#check) | YouTube accepts the sign-in with both scopes the uploader needs. This uses none of the API quota |
  | [cleaner](../cleaner/README.md#check) | the four data folders are there |

  Every job's check runs, even once one fails. A check that fails with a temporary error, such as ballchasing not answering, runs again after each of `run.retry_waits_seconds`, as a job does. Each job's check ends at the first problem it finds, as the job would.

If anything is not ready, the run doesn't start: it takes no match, cleans nothing, and exits with code 1. The log has one `Not ready:` line per problem, with what the job printed, and the pop-up at the end lists them all. Fix them, then start the run again. So Rocket League with BakkesMod, and OBS, must be open when any run starts, a scheduled one too.

The checks take about 15 s. Each job's check also rebuilds the job's image, so after a code change the first run takes longer here, and the job's own runs reuse that image.

To only check, without starting a run, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --check
```

It goes through the same steps as a run, up to the jobs' checks: it also starts the DB and applies pending migrations. Then it logs `Everything is ready to run.` and exits with code 0, or lists what is not ready, in the log and in a pop-up, and exits with code 1. It doesn't check while a run is in progress, which would find OBS recording: it says so and exits with code 1. Use it after setting up the PC or editing `settings.toml` or `.env`, and before leaving a scheduled run to itself. The page's **Check** button runs it too (see [UI](#ui)).

### How many videos

`--videos N` on the command line sets how many videos the run puts on YouTube. Without it, the run takes `run.video_count` from `settings.toml`. A video counts once YouTube has it with its thumbnail: the run doesn't wait for YouTube's processing.

The videos in progress count toward them, and the run takes them first, the closest to YouTube before the others. In progress means `assembling`, with its matches waiting for a download, a render or the edit, or `edited` without its video and thumbnail on YouTube yet. These don't count:

- a video set aside for you (`waiting_for_user`), until you put it back in line
- a video that lost a match (`incomplete`), until the scraper finds it another one
- a `failed` video
- a video YouTube has, while it processes it, or once it's `uploaded` or `cleaned`

For example, with `--videos 5`, `batch_size = 2` and 1 video in progress, the first batch finishes that one and asks the scraper for 1 more. The second batch makes 2, and the third the last one.

When more videos are in progress than the run needs, for example 4 with `--videos 2`, it finishes the 2 closest to YouTube, asks the scraper for none, and leaves the others for the next run. A job takes the matches of the oldest video first, so some matches of those others can still be downloaded or rendered on the way.

A video that fails or loses a match doesn't count, and a later batch makes up for it. The rest of a video that lost a match isn't downloaded or rendered until the scraper has repaired it. A run can still end with fewer videos than asked for:

- the scraper finds no more videos: no listed player has enough unused replays
- a batch set a video aside for you: the run cleans up after that batch and ends, since the next render would likely need you too
- YouTube took no more uploads: the run cleans up after that batch and ends, since nothing more could be uploaded or cleaned
- the renderer failed too many matches: the run stops (see [How it follows the jobs](#how-it-follows-the-jobs))

The pop-up at the end then says how many videos it put on YouTube, and why not more.

### How it follows the jobs

A job takes the first match or video in line for it, and the orchestrator can't choose another. Before each run of a job, the orchestrator reads from the DB which one the job will take. After the run it reads it again:

- **It moved on**: the match is `downloaded` or `rendered`, or the video is `edited`, got its title, or is on YouTube with its thumbnail. The stage goes on with the next one.
- **The job set it to `failed`**, or the video lost a match in the editor: the match or the video itself is at fault, such as a replay gone from ballchasing or a title YouTube refuses. The stage goes on with the next one. A video that lost a match waits for the scraper to repair it, and a later batch makes up for it.
- **The renderer counted a failed attempt**: the renderer takes the same match again, and sets it to `failed` on its last attempt, `renderer.max_attempts`. The stage's count doesn't include a retry.
- **Nothing changed**: the job's [exit code](../common/README.md#exit-codes) says why, and the last line it printed says what went wrong:

  | Exit code | What it means | What the orchestrator does |
  |---|---|---|
  | 75, temporary | The network, a timeout, ballchasing or YouTube down, headless Chromium or ffmpeg that crashed | Runs the job again after each wait of `run.retry_waits_seconds` (30 s, 1 min and 2 min in the example). It takes the same match or video. If the last try fails too, the run stops. |
  | 79, needs you | The renderer lost the game's focus, or Rocket League, BakkesMod or OBS is not ready | Asks you what to do. See [When it needs you](#when-it-needs-you). |
  | 76, YouTube limit | YouTube's daily quota is used up, or the channel reached its upload or thumbnail limit, or the uploads of the last 24 hours reached `uploader.max_uploads_in_24_hours` | Pauses uploads for the rest of the run, of videos and shorts. The videos stay `edited` and the shorts `ready`, and the next run uploads them. The batch's other stages and the cleaner still run, then the run starts no more batches. |
  | Any other: 78 (setup), 1 (unexpected) | A setting, a token, the sign-in, a missing file, a full disk, a bug | Stops the run: the setup is at fault, not the match or the video, and the next one would fail the same way. |

The scraper, the cleaner and the uploader's check of YouTube's processing don't take one match or video, but follow the same rule: a temporary failure is tried again after the same waits, and any other failure stops the run.

Each stage starts with the oldest video, so what a run that stopped left behind goes first.

**Too many render failures.** A setup problem can look like a bad match to the renderer, and then it would fail match after match. So once the renderer has failed `run.render_failures_in_a_row` matches in a row, or `run.render_failures_in_run` in the run (2 and 3 in the example), the render stage ends there. A failed render attempt that the renderer tries again doesn't count, and neither does a failure in another job. A match rendered in between starts the count in a row over, across batches too. The matches already rendered still go through the other stages, and the clean-up runs, then the run stops with exit code 1. The pop-up says why, and the summary lists each failed match with its error.

`--job` refuses to run a job while a run is in progress: the job could take what the run expects, and the run would stop.

### Shorts

With `shorts.enabled`, a run also makes one vertical short per match, and packages each one in `<folders.shorts>/ready/` and uploads it to YouTube. You post it on Instagram and TikTok from its package, which stays there. They are counted apart from the videos: `--videos`, the batches and the videos in progress don't depend on them.

- **Making them**: the [editor](../editor/README.md#shorts) makes a video's shorts just before the video, in the same run of the job. They stay if the full edit then fails.
- **Packaging them**: the [metadata job](../metadata/README.md#shorts) gives each rendered short its text and package, one per run of the job, logged as `[shorts_metadata]`. The run does it at its start, for the shorts earlier runs left, and in each batch before the uploads. It takes every rendered short, whatever became of its video, and whether or not uploads are paused.
- **Uploading them**: once a video is on YouTube, the [uploader](../uploader/README.md#shorts) uploads every short that waits, the oldest first, one per run of the job, logged as `[shorts_upload]`. So each video of a batch is followed by its shorts. Those of a video still in progress wait for its upload, and those of a failed video, or of a match in no video, go up all the same: after the batch's last video, or before the run ends when there is no video to work on.
- **The limit**: YouTube takes about 10 uploads in 24 hours from a channel, so `uploader.max_uploads_in_24_hours` counts videos and shorts together. Once it is reached, uploads are paused and the run starts no more batches. Nothing is kept free for later videos: with several videos in a run, the last ones may have to wait for the next run.
- **A short that can't be packaged or uploaded never stops the run.** After a temporary error (75), the job runs again after each wait of `run.retry_waits_seconds`. If the last try fails too, or at once with any other error, the short is set aside: this run doesn't try it again and goes on with the next one, and the next run tries it again. A short's upload that used up its retries also stops the other shorts' uploads until another video is on YouTube, as YouTube most likely can't be reached. A short at fault itself is `failed`, and isn't tried again.
- **A temporary error while the editor makes a short** counts as one of the edit: the editor runs again after a wait, and gives up on the short after `shorts.max_attempts` tries.

The summary counts the shorts the run made, packaged or uploaded, and those YouTube was still processing when it started, then says why each one failed or was set aside. The pop-up at the end lists only those problems:

```
Shorts: 3 processing on YouTube, 1 failed, 1 skipped (no eligible goals).
  Short v12-m31-0a1b2c3d failed at the render stage: <its error>
```

### Top goals

With `top.enabled`, a run also makes the "Top 20 goals" videos, from the best goals of the videos already uploaded. You start nothing: a top is due once `top.goals_to_pick_from` goals wait for one (see the [DB](../db/README.md#tops)).

- **When**: before the first batch, then again before each later one. A top that becomes due with the last video of a run is made first by the next run.
- **It counts as one video** of `--videos`, takes the next free one of the videos' slots, and counts toward the limit of 24 hours.
- **How**: four jobs, logged as `[top_record]` ([renderer](../renderer/README.md#tops)), `[top_edit]` ([editor](../editor/README.md#tops)), `[top_metadata]` ([metadata](../metadata/README.md#tops)) and `[top_upload]` ([uploader](../uploader/README.md#tops)). The DB says what the top needs next, so a run goes on where a stopped one was. Then the ready shorts go up, and the clean-up runs. A top of 20 takes about 40 minutes and its upload.
- **A top never stops the run.** After a temporary error (75), its job runs again after each wait of `run.retry_waits_seconds`. If the last try fails too, or at once with any other error, the top is left for the next run, and this one goes on with the videos. The same once `top.max_failed_goals` of its recordings failed for good, or the editor could not use that many clips.
- **When the recording needs you**, the same pop-up asks (see [When it needs you](#when-it-needs-you)). **Continue**, or no answer in time, leaves the top for the next run and goes on with the videos.
- **Once uploads are paused**, a finished top waits for the next run to upload it, and this run ends, as with a video.
- **If YouTube can't process it**, it stops counting, its files are cleaned, and the pop-up at the end says so. Its goals and its number stay used: the next top needs new goals.

### When it needs you

The orchestrator reaches you with Windows pop-ups. A question waits `run.answer_timeout_minutes` for an answer (5 in the example). Without one, the run goes on as described below, so a run that nobody watches, overnight for example, never gets stuck.

**The renderer needs you.** Rocket League lost focus, or the game, BakkesMod or OBS is closed, crashed or not ready. A pop-up, in front of every window, names the match and the problem. Fix it, then choose:

- **Try Again**: the renderer renders the match again from the start. It asks again each time the problem comes back.
- **Continue**, or no answer in time: the match's whole video is set aside with the status `waiting_for_user`, and its `error` says why. The render stage ends there, and the other `downloaded` matches wait for the next run. The rest of the batch goes on, for the videos whose matches are all rendered, then the clean-up, and the run starts no more batches.
- **Cancel**: the run stops.

**Videos waiting for you.** At the start of the next run, after the clean-up, one pop-up lists the videos set aside. **Yes** puts them back in line, ahead of newer videos, and their matches go on from where they were. **No**, or no answer in time, leaves them waiting, and the next run asks again. A waiting video keeps its files: the cleaner doesn't touch them.

**At the end of the run**, if something needs you, one pop-up lists it, with the path of the log:

- why the run stopped, such as the renderer failing too many matches
- the run put fewer videos on YouTube than you asked for, and why
- uploads were paused, and why
- videos set aside for you
- warnings, such as a video that went public with a thumbnail YouTube picked, because YouTube refused the one the metadata job made, or a title that came from `settings.toml`, because the LLM gave nothing usable
- shorts that failed or were set aside, and why
- a top that failed, was left for the next run or lacks goals, and why

This pop-up doesn't hold the run, and it is not in front of other windows, so it never takes the focus from Rocket League. It stays until you close it. Ctrl+C shows no pop-up.

The pop-ups show on the desktop the orchestrator runs on. If you start it from Windows Task Scheduler, choose **Run only when user is logged on**: a task that runs whether you are logged on or not runs out of sight, without the pop-ups, and the renderer can't drive the game there either.

### Files on disk

The uploader marks a video `uploaded` only once YouTube has processed it, which takes a few minutes after the upload. The run doesn't wait for that, so a batch's videos are usually still processing at the clean-up right after it, and get cleaned after the next batch, or at the start of the next run. So up to two batches' files are on disk during a run, and about one between runs. A minute of video takes about 1.8 GB on average, for the render and the edited video, and up to 2.8 GB in some arenas. So a video takes 18 to 28 GB, and two batches of 2 videos take about 90 GB. `run.batch_size` sets how much that is, whatever the number of videos. The files of a video that lost a match also stay until it is repaired or let go. The renderer needs `renderer.min_free_disk_gb` free to start.

## Logs

Everything a run prints, its own lines and each job's output, goes to the console and is appended to `<folders.logs>/orchestrator-<YYYY-MM-DD>.log`, the file of the day the run started. Each line starts with the time, and each job's lines with the job's name. In this run of `--videos 2`, a match failed in the first batch, so the second one finds another match for its video:

```
2026-12-17 09:00:00 Run started.
2026-12-17 09:00:00 Checking that Docker is running.
2026-12-17 09:00:00 [docker] 29.5.3
2026-12-17 09:00:00 Starting the DB.
2026-12-17 09:00:01 [db]  Container autohighlights-db-db-1 Healthy
2026-12-17 09:00:01 Applying the DB migrations.
2026-12-17 09:00:02 Checking the scraper.
...
2026-12-17 09:00:04 [scraper] Ready:    the DB and ballchasing accept the settings.
...
2026-12-17 09:00:16 Everything is ready to run.
2026-12-17 09:00:16 Putting 2 videos on YouTube, in batches of up to 2.
2026-12-17 09:00:17 Checking which uploaded videos YouTube finished processing.
2026-12-17 09:00:23 [uploader] Uploaded: 11 (Dark) (https://youtu.be/Xk3pQ9vR2aT): YouTube finished processing it.
...
2026-12-17 09:00:24 Cleaning the files that are no longer needed.
...
2026-12-17 09:00:28 [cleaner] Cleaned:  1 uploaded video. 22.40 GB freed
2026-12-17 09:00:28 Batch 1: 0 of 2 videos on YouTube so far.
2026-12-17 09:00:28 Finding the replays of 2 videos.
2026-12-17 09:00:35 [scraper] Video:    12 (Zen, ranked-doubles): 2 matches, 10:17
...
2026-12-17 09:00:35 [scraper] Video:    13 (Vatira, ranked-doubles): 2 matches, 12:40
...
2026-12-17 09:00:35 [scraper] Saved:    96 new replays. 154 replays wait for more of the same player.
2026-12-17 09:00:35 [scraper] Found:    the replays of 2 videos.
2026-12-17 09:00:35 Downloading match 1 of 4: 0b5e350a-f242-4b1b-bdfe-7da696d051d4 of video 12 (Zen).
...
2026-12-17 09:00:39 Downloaded: 0b5e350a-f242-4b1b-bdfe-7da696d051d4 of video 12 (Zen).
...
2026-12-17 09:16:10 Rendering match 3 of 4: 9c1d0b7e-4a2f-4c8e-9d3b-2f6a1e5c7b90 of video 13 (Vatira).
...
2026-12-17 09:16:40 Failed: 9c1d0b7e-4a2f-4c8e-9d3b-2f6a1e5c7b90 of video 13 (Vatira): Render rejected: Rocket League reports the replay file as corrupted.
2026-12-17 09:16:40 Editing video 1 of 1: 12 (Zen).
...
2026-12-17 09:40:11 Batch 2: 1 of 2 videos on YouTube so far.
2026-12-17 09:40:11 Finding the replays of 1 video.
2026-12-17 09:40:15 [scraper] Repaired: 13 (Vatira), with 1 new match: 2 matches, 11:52
...
2026-12-17 10:25:10 Videos on YouTube: 2 of 2.
2026-12-17 10:25:10 Summary:
2026-12-17 10:25:10   Downloaded: 5 matches.
2026-12-17 10:25:10   Rendered: 4 matches, 1 failed.
2026-12-17 10:25:10   Edited: 2 videos.
2026-12-17 10:25:10   Thumbnail and title made: 2 videos.
2026-12-17 10:25:10   Uploaded: 2 videos.
2026-12-17 10:25:10   Failed in the renderer: 9c1d0b7e-4a2f-4c8e-9d3b-2f6a1e5c7b90 of video 13 (Vatira): Render rejected: Rocket League reports the replay file as corrupted.
2026-12-17 10:25:10 Run finished in 1:25:10.
```

The log calls a video by its ID in the DB and its player, such as `12 (Zen)`.

`folders.logs` is `data/logs` at the repo root in the example, which is ignored by git. Log files are never deleted.

While a run, check or job holds the run lock, `orchestrator-status.json` in the same folder says what it is doing, for the [UI](#ui). It writes the file once it takes the lock, rewrites it at each step, batch and question, and deletes it when it releases the lock. A run that was killed leaves the file behind: the UI ignores it, since nothing holds the lock, and the next run replaces it.

Job images are built with `--quiet-build`. A build that fails still prints its error and the line of the `Dockerfile` that failed, but not that line's output. To see it, build the job's image with `docker compose build` in its folder.

## Failures

A run that gets through every step exits with code 0, even if some matches or videos failed, some videos were set aside for you, the scraper ran out of replays, uploads were paused, or it put fewer videos on YouTube than asked for: the summary and the pop-up at the end list them, and each failed match's or video's error is also in its `error` column. A run that stops logs the summary of what it did, shows why in the pop-up, and exits with code 1. Every step is safe to run again, so the next run picks up where this one stopped.

| What went wrong | What happens |
|---|---|
| A job's check fails before the run: a setting, a token, the YouTube sign-in, a file, Rocket League, BakkesMod or OBS | `Not ready: <job> exited with code <n>: <its last line>` for each job whose check failed, then `Run stopped: <n> checks failed. Fix what each says, then try again.` No work is taken and nothing is cleaned. See [Ready to run](#ready-to-run). |
| A job sets its match to `failed` | `Failed: <match>: <error>`. The stage goes on, without the other matches of that video. A later batch finds it another match, or makes another video in its place. |
| A job sets its video to `failed` | `Failed: <video>: <error>`. The stage goes on with the next video, and a later batch makes another in its place. |
| The renderer fails `run.render_failures_in_a_row` matches in a row, or `run.render_failures_in_run` in the run | `The renderer stage ends here, and the run stops once the batch is done: the renderer failed 2 matches in a row. Something other than the matches may be at fault: see each one's error in the summary.` The batch's other stages and the clean-up still run, then `Run stopped: the renderer failed ...`. |
| YouTube could not process a video the run uploaded, as the uploader finds at a later check | `Failed: <video>: YouTube reports the video as <status>. Another video takes its place.` A later batch makes another video. If YouTube fails it after the run, the next run doesn't make up for it. |
| A job fails with a temporary error (75): ballchasing or YouTube can't be reached, a timeout | `Trying the <job> again in 30 s (retry 1 of 3): it failed with a temporary error: <its last line>`, then after each wait of `run.retry_waits_seconds`. If the last try fails too: `Run stopped: <job> failed with a temporary error 4 times in a row: <its last line>`. The match or video stays where it was, for the next run. |
| The renderer needs you (79): Rocket League or OBS is closed, the game lost focus | A pop-up asks you. See [When it needs you](#when-it-needs-you). If you choose Cancel: `Run stopped: you chose to stop it when the renderer needed you for match <match>: <reason>`. |
| No more uploads for now (76): YouTube's daily quota, the channel's upload or thumbnail limit, or `uploader.max_uploads_in_24_hours` | `Uploads paused for this run: <reason> The next run uploads what is left.` The upload stage and the next check of YouTube's processing are skipped. The cleaner still runs, then the run starts no more batches. |
| A job exits with any other code without changing its match or video: a setting is wrong, the token or the sign-in is refused, a file is missing, the disk is full, an unexpected error | `Run stopped: <job> exited with code <n> and match <match> is still <status>: <its last line>`, or the same with its video. It stays where it was, for the next run. |
| A short can't get its package | `Set short <key> aside for this run: <the job's last line>`, or `Failed: short <key>: <error>` if the short is at fault. The run goes on. See [Shorts](#shorts). |
| The LLM can't start: Docker can't use the GPU, or the model can't be downloaded | `Warning: The LLM can't start, so the titles and descriptions come from settings.toml: <step> exited with code <n>: <its last line>`, and the run goes on. With `--check`: `Not ready: <step> exited with code <n>: ...`. |
| A step fails: the DB doesn't get healthy, a migration fails, the scraper or the cleaner fails other than temporarily | `Run stopped: <step> exited with code <n>: <its last line>`. The steps after it don't run: a cleaner that fails at the start stops the run before the scraper. |
| The uploader's check, at the start of the run or after a batch, fails other than temporarily without changing any video: the YouTube sign-in is refused | `Run stopped: uploader exited with code <n>: <its last line>`. The steps after it don't run, the cleaner included. |
| The scraper finds fewer videos than asked for: no other listed player has enough replays | `The scraper found the replays of <n> of <m> videos, so the run asks it for no more: <its last line>`. The run finishes the videos it has, then ends with `Nothing waits for any stage.` The pop-up at the end says how many videos it put on YouTube, with the scraper's last line. Exit code 0. |
| The DB can't be read | `Run stopped: DB error: ...` |
| `settings.toml` is missing, isn't valid TOML, or `folders.logs` is invalid | `The run stopped: ...` on the console and in a pop-up, and exit code 1, before any step runs and without a log. For a missing file: `Copy settings.example.toml to settings.toml`. |
| A setting is missing, unknown or invalid, `--videos` is not a whole number of 1 or more, or `.env` still holds a key that `settings.toml` replaced | `Invalid setting: <where>: <what is wrong>` for each one, then `Run stopped: <n> settings are invalid. Fix each one, then try again.`, before any step runs. |
| An unknown command-line argument, `--videos` without a number, or arguments that don't go together, such as `--count` without `--job scraper` | It prints the usage and the error, and exits with code 2 before running any step, without a log or a pop-up. |
| Docker Desktop is not running | `Run stopped: Docker is not running. Start Docker Desktop, then try again. Docker says: <its error>`, before any other step. |
| `docker` is missing | `Run stopped: could not run docker: ...` |
| The renderer's `.venv-win` Python is missing | `Not ready: could not run <its path>: ...`, among the problems the checks found. |
| Another orchestrator run is in progress | `Another orchestrator run is in progress, so this one leaves the jobs to it.` Exit code 0. With `--check`: `Check stopped: another orchestrator run is in progress. ...`, and with `--job`: `Job stopped: another orchestrator run is in progress. ...`. Exit code 1. |
| `POSTGRES_HOST_PORT` is not set | It exits with code 1 before running any step, with the message on the console. |
| The log folder can't be created or written | It exits with code 1 before running any step. |
| The pop-up at the end can't be shown | `Could not show what needs you in a pop-up: ...`. The run's exit code doesn't change. |
| Ctrl+C | The summary, `Run interrupted.`, and exit code 130, without a pop-up. The job that was running stops too. What it was working on stays where it was, as each job's README describes for a killed run. |

## Setup

Once per PC:

1. **Python.** Install Python 3.13 or newer for Windows. Then, from the `orchestrator` folder:

   ```powershell
   py -m venv .venv-win
   .venv-win\Scripts\pip install -r requirements.txt -e ..\common
   ```

2. **Docker Desktop**, with `docker` on the PATH, and an NVIDIA GPU that containers can use, for the [LLM](../llm/README.md#setup).
3. **The jobs.** Set up each job as its README says, in particular:
   - The [renderer](../renderer/README.md#setup): its `.venv-win`, Rocket League with BakkesMod and the AutoHighlights plugin, and OBS. The orchestrator runs it with `renderer\.venv-win\Scripts\python.exe`.
   - The [metadata job](../metadata/README.md#setup)'s SSL badge, `ssl.png` in `folders.assets`.
   - The [uploader](../uploader/README.md#setup)'s Google Cloud project and YouTube sign-in.
4. **`.env`.** Fill in the `.env` file at the repo root with the secrets and the DB connection (see `.env.example`), as the jobs' READMEs say. The orchestrator reads the DB at `127.0.0.1:${POSTGRES_HOST_PORT}`, like the renderer.
5. **`settings.toml`.** Copy `settings.example.toml` at the repo root to `settings.toml`, and change what you need (see [Settings](#settings)).
6. **Check it.** With Docker Desktop, OBS and Rocket League with BakkesMod open, run `run_pipeline.py --check` (see [Ready to run](#ready-to-run)). It says what is not ready yet.

## Run

1. Start Docker Desktop.
2. Open OBS, then Rocket League with BakkesMod injected, and stay at the main menu.
3. From the `orchestrator` folder, in PowerShell or cmd:

   ```powershell
   .venv-win\Scripts\python run_pipeline.py --videos 10
   ```

   Without `--videos`, it uses `run.video_count`. A run with many videos can take many hours: each render lasts as long as its replay, so a video takes 10 to 15 minutes to render, and about 1.5 times that to edit. You can also start it from the [UI](#ui).

   It first makes sure everything is ready, and doesn't start if something isn't (see [Ready to run](#ready-to-run)). Add `--check` to only check.

**Leave the PC alone during the render stage.** The renderer brings Rocket League to the foreground for each replay. If the game loses focus, the render stops, and a pop-up asks you what to do (see [When it needs you](#when-it-needs-you)). The other stages don't need the game.

### One job

For developers: `--job <name>` runs one job once, with the settings of `settings.toml`, as a run runs it. It goes through the same start as a run, the settings, Docker and the DB, and refuses to run while a run is in progress. Then it runs the job, logs its output, and exits with code 0 if the job did, or 1 otherwise, after logging the job's exit code and last line. It doesn't try the job again, asks nothing, and shows no pop-up: the console shows what happened. It doesn't run the other jobs' checks either.

```powershell
.venv-win\Scripts\python run_pipeline.py --job editor           # edits the oldest video whose matches are all rendered
.venv-win\Scripts\python run_pipeline.py --job editor --check   # only the editor's check
.venv-win\Scripts\python run_pipeline.py --job scraper --count 3   # finds the replays of 3 videos
.venv-win\Scripts\python run_pipeline.py --job shorts           # makes the shorts of the next video waiting for its edit
.venv-win\Scripts\python run_pipeline.py --job shorts_metadata  # packages the oldest rendered short
.venv-win\Scripts\python run_pipeline.py --job shorts_upload    # uploads the oldest ready short to YouTube
.venv-win\Scripts\python run_pipeline.py --job top              # makes the whole top in progress, or the next one if it is due, and uploads it
.venv-win\Scripts\python run_pipeline.py --job top_record       # only records its clips
.venv-win\Scripts\python run_pipeline.py --job top_edit         # only makes its video
.venv-win\Scripts\python run_pipeline.py --job top_metadata     # only makes its title, description and thumbnail
.venv-win\Scripts\python run_pipeline.py --job top_upload       # only uploads it
```

The jobs are `scraper`, `downloader`, `renderer`, `editor`, `metadata`, `uploader` and `cleaner`, then `shorts`, `shorts_metadata` and `shorts_upload` (the editor, the metadata job and the uploader for the shorts only, which need `shorts.enabled`), then `top_record`, `top_edit`, `top_metadata` and `top_upload`, each a part of a "Top 20 goals" video, and `top`, which does what the top still lacks. `top` works as in a run, even with `top.enabled` off: it tries again after a temporary error, and asks you with a pop-up. If no top is due, it says how many goals wait. With `--check`, it checks its four parts. A job takes the first match or video in line for it, as in a run. The scraper needs `--count N`, how many videos to find the replays of. `--videos` doesn't go with `--job`.

## UI

A page on this PC to watch the orchestrator, check that everything is ready, edit `settings.toml` and start a run. With Docker Desktop running, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python ui_server.py
```

Then open <http://127.0.0.1:8765>. `--port N` serves it on another port. It answers only on this PC, at `127.0.0.1`, and only to the names `127.0.0.1` and `localhost`, so a web page elsewhere can't reach it. Ctrl+C in its console stops it. After updating the code, install the requirements again (see [Setup](#setup)): the page needs FastAPI, uvicorn and tomlkit.

The page shows:

- **Check**: whether everything was ready at the last check from the page, with the **Check** button.
- **Run**: whether a run, a check (`--check`) or a job (`--job`) is in progress, wherever it was started: the page, a console or Task Scheduler. For one in progress: when it started, and the step it started last, such as `Rendering match 2 of 5: <id> of video 12 (Zen)`, with how long ago. For a run, also its batch, and the videos on YouTube so far of the videos asked for. When a pop-up waits for your answer, the page shows its question: answer it in the pop-up on the desktop. The page refreshes every 3 s.
- **Matches and videos**: how many matches wait for the download and the render, and how many videos for each later stage. How many videos YouTube is still processing, and how many are uploaded, cleaned, waiting for you, waiting for a match to replace one they lost, and failed. How many matches failed, and how many replays the scraper may use are saved until their player has enough for a video, or — while `[scraper]` has a problem.
- **Shorts**: how many wait to be made, wait for their package, wait for their upload, are processing on YouTube, and are uploaded. How many are blocked: they were never made, and their video is past its edit. How many were skipped or failed, by reason. Then the last 20 with a package, on YouTube or not, newest first, with their title and folder, without those whose folder you deleted.
- **Top goals**: what the top in progress needs next, or how many goals the next one takes. How many goals wait for it, and how many tops are processing on YouTube, uploaded, or failed.
- **Settings**: every setting of `settings.toml`, by section. A list, such as `metadata.titles.hooks` or `uploader.slots`, takes one item per line.

**Start** runs `run_pipeline.py --videos N`, with N the number in the box, which is `run.video_count` at first. It first checks the settings and `.env` as the run does, and lists what is wrong instead of starting. It is disabled while a run, check or job is in progress. Then the run goes as it does from a console: it makes sure everything is ready, its questions and its end pop-up show on the desktop, and it writes the day's log. It runs in the background, without a console window, so it opens no window that would take the focus from Rocket League, and it goes on when you stop the page or close its console. Opened again, the page shows it.

**Check** runs `run_pipeline.py --check` (see [Ready to run](#ready-to-run)) in the background, as Start runs a run, and is disabled at the same times. Its pop-up still shows on the desktop when something is not ready. Then the indicator says:

- **Not checked**: no check from the page ended since the page's server started.
- **Checking**: the check is in progress.
- **Ready**, in green, with when: the last check passed.
- **Needs attention**, in orange, with each problem found:
  - the last check found something not ready: the same `Not ready:` lines as its pop-up. Fix them, then check again.
  - or, once a check passed, a run started from the page stopped, with why, or failed a match or a video, with each one: check again to see what is wrong.

The indicator lasts as long as the page's server runs: stopping it forgets it, and the page starts again at Not checked. Only checks and runs started from the page change it, and a run changes it only once a check passed, so before that a run that fails leaves it at Not checked. A run that goes well leaves it as it is. Start doesn't depend on it: a run makes sure everything is ready itself before it takes any work.

The page learns how a check or run ended from the file it gives it with `--result FILE`, in the temporary folder: whether it got through it all, what its end pop-up says, and each match or video that failed. The page reads it at the end and removes it.

Until the run takes the run lock, the page says it is starting: the run checks the settings, Docker and the DB. If it stops there, such as when Docker is not running, the page goes back to idle, and the pop-up at the end says why.

**Save** checks every setting as a run does, lists each problem, and writes nothing until each one is fixed. It rewrites only the settings you changed, so the comments and the layout of `settings.toml` stay. A run reads `settings.toml` when it starts, so a change saved during a run applies from the next run, as the page says. If `settings.toml` changed since the page loaded it, such as by hand, Save refuses to undo that change: **Reload**, then make your change again. Without `settings.toml`, the form shows the settings of `settings.example.toml`, and Save creates `settings.toml` from it, comments included. If `settings.toml` is not valid TOML, the page shows why and no form: fix it by hand, then reload.

The page knows what is in progress from the DB, which tells whether something holds the run lock, and from the status file the holder writes (see [Logs](#logs)). If the DB can't be reached, the page says so, and shows only the run it started itself.

## Settings

Every value a job can change lives in `settings.toml` at the repo root, which git ignores. `settings.example.toml` lists every setting with what it does, and its values are the defaults: copy it to `settings.toml` to start. The jobs have no defaults of their own: the orchestrator is their only source.

| Section | What it sets |
|---|---|
| `[run]` | The orchestrator's own: how many videos a run makes, the batch size, the waits before each retry, the render failures that stop a run, and how long a pop-up waits for an answer |
| `[folders]` | Where the replays, renders, edited videos, thumbnails, pictures, logs and shorts go: absolute, or relative to the repo root. The shorts' folder can't be the same as another one, nor inside or around one, because the ready shorts in it are never deleted |
| `[channel]` | The videos' language, for YouTube and the overlays |
| `[scraper]` | Which replays make a video: the players a video can be about, with the names the texts give them, the playlists in order of preference (`private`, `ranked-doubles` or both), the oldest games it uses, how many days back go first, how long a video lasts, how many matches it joins, and the shortest match |
| `[renderer]` | The video's size and frame rate, how many attempts a match gets, the free space it needs, the sound check, and the longest replay |
| `[editor]`, `[editor.texts]` | The encoding, the fades, how long a demolition shows, and every text on the overlays, with the intro's header of each playlist |
| `[metadata]`, `[metadata.titles]`, `[metadata.bad_titles]`, `[metadata.standout]`, `[metadata.words]`, `[metadata.llm]`, `[metadata.moment]` | The titles' ending and how often a title says a fact, the description's learning text and list of matches, the hooks and fact titles for good and bad matches, the stats worth a title and the words that say each fact, the LLM's model, retries and banned words, the badge, the thumbnail's size and zoom, and the rules for its moment (see [metadata](../metadata/README.md#the-title-and-description)) |
| `[metadata.ranked]`, `[metadata.private]` | What the texts say of each playlist's matches: the kind of match, the words that would be false of it, and its shorts' hashtags, at most 4 per platform. The intro's headers can't have those words either |
| `[metadata.shorts]` | The shorts' text when the LLM writes nothing usable: the titles for one goal and for several goals, all from one match, and the caption. Also the longest name a title shows and what shows instead (see [metadata](../metadata/README.md#shorts)) |
| `[metadata.top]` | The title, the description and the thumbnail's texts of the "Top 20 goals" videos, and how long before the goal the thumbnail's frame is (see [metadata](../metadata/README.md#tops)). The texts must fit YouTube's limits with `top.goals` goals |
| `[uploader]` | The publishing schedules of the videos and of the shorts, the YouTube fields, the most uploads in 24 hours, and the upload and thumbnail retries |
| `[top]` | The "Top 20 goals" videos (see [Top goals](#top-goals)): whether runs make them, how many goals one has, how many must wait for one to be due, when a run gives up on one, and how much of each goal its clips show (see the [renderer](../renderer/README.md#tops)) |
| `[shorts]` | The vertical shorts, one per match, off to start: how long a short lasts, each play's window around its goal, the shortest build-up, the gap after the previous goal, the size and the highest frame rate, the label and its safe margins, the encoding, the sound's fades, and how many times a short is tried (see the [editor](../editor/README.md#shorts)) |

`settings.toml` must list every setting. Before anything else, a run, `--check` and `--job` read it and list each setting that is missing, unknown or invalid, such as `editor.crf` over 51, a title phrase without `{name}` or a slot that is not `HH:MM`, and don't start until each one is fixed. A whole section missing, as when a new one comes with an update, says to copy it from `settings.example.toml`: nothing writes to `settings.toml` but you and the page's Save. Then the run passes each job the sections it reads, through its environment, and the folders as absolute paths.

`.env` keeps only the secrets and the DB connection. A run refuses a `.env` that still holds a key that `settings.toml` replaced, such as `RENDERS_HOST_DIR` or `UPLOAD_SLOTS`, and says which setting took its place, so an old value is never ignored without a word.

## Tests

The tests run small Python commands, or fake jobs on made-up videos and matches in memory, in place of the jobs, and answer the pop-ups' questions with fakes. The UI's tests call its server in-process, with a fake that starts no run. So they need neither Docker, the game nor the DB, and show no pop-up. From the `orchestrator` folder:

```powershell
.venv-win\Scripts\pip install -r requirements-dev.txt
.venv-win\Scripts\python -m pytest
```
