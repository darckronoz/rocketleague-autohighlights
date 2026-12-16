
12/5/2026 all the jobs are done, now to fully automate this I need to create an orquestrator
- [ ] Orquestrator (This will be the one that the user will need to run once (with OBS and rocket league already open) and it will be in charge of calling every job when needed based on the status of the matches on DB). See [orchestrator/README.md](orchestrator/README.md).
   - [x] Call the scrapper and get 5 matches with pros that are not yet on the DB. the output is 5 new matches on DB ready to be worked on, it will work on batches of five (`run.batch_size` in `settings.toml`): each job handles the whole batch, one match at a time, before the next job starts
   - [x] Download, Render, Edit, Create Metadata and thumbnail, Upload and Clean each match.
   - [x] Initial clean-up stage: before a run starts, run the cleaner on the matches finished in earlier runs, so everything is clean before starting.
   - [x] Exception and error handling, in case of an error on any job this will need to be able to retry or continue with the next one if needed
   - [x] set a custom amount of videos, so I start the orquestrator and put "I want 50 videos for today" (not in text obviously, as a param) and the orchestrator will run until the 50 videos are ready (`--videos 50`, or `run.video_count` in `settings.toml`; the matches in progress count, see [orchestrator/README.md](orchestrator/README.md#how-many-videos))
   - [x] Be aware that everything is ready to run, it will need to do a health check to DB and now if the .env values are there and working, everything before allowing the user to start a run, so that it only runs if everything is ready (each job checks itself with `--check` before every run, and `run_pipeline.py --check` only checks, see [orchestrator/README.md](orchestrator/README.md#ready-to-run))
   - [ ] All must be possible to set from the orquestrator, so it will need to first to an initial setup and ask for all the needed things to start working also everything that is customizable on the jobs must be done trought here (UI or some local page)
      - Backend done: every value a job can change is in `settings.toml`, which the orchestrator checks before each run and passes to each job (see [orchestrator/README.md](orchestrator/README.md#settings)).
      - First UI done: a local page edits every setting of `settings.toml`, shows where the run is and the matches per stage, checks that everything is ready with an indicator for the session, and starts a run for N videos (see [orchestrator/README.md](orchestrator/README.md#ui)). Polish to come.
      - [ ] customize how many videos a day and at what times (`[uploader]` slots, in the UI's settings).
      - [ ] see the initial bank of phrases and description and be able to customize it aswell (`[metadata]`, in the UI's settings).
      - [x] change all the output paths (`[folders]`).

IDEAS:
- [ ] A monitoring page or some monitoring tool, where all the logs or a UI of what the full thing is doing. (First version: the UI shows what the run is doing, without the logs yet.)
- [ ] be able to see the current amount of in progress matches (this will also be usefull if some of the steps can be done not in line one after the other but async or by batches). (First version: the UI's matches per stage.)
- [ ] have a render queue (as the renderer is the only thing that needs to run on focus and with OBS and the game open, in the future we could have the orquestrator on mode download only, it will only download a custom amount and leave ready to render, then at a specific time start only rendering and it renders everything, and then run the other steps until the upload), just so that the orquestrator can do other things while the PC is in use and use the not use time of the PC (off hours) to only render.

JOBS:

- [x] Scrapper (the one that looks for the plays on ball chase) will need the username of the player (or unique id) and a date range. See [scraper/README.md](scraper/README.md).
- [x] Container DB (just a DB to save the status of each job so that every job can resume an in progress job in case of an unexpected failure or shutdown). See [db/README.md](db/README.md).
- [x] Downloader (the jobs that grabs the jobs from the DB with a 'ready' status, downloads it and puts it on 'downloaded'). See [downloader/README.md](downloader/README.md).
- [x] Renderer (the main and complex thing) (This one is an automation of rocket league to grab the file from ballchasing as input and output a video ready to be edited). See [renderer/README.md](renderer/README.md).
- [x] Editor (this one edits the video, for now it should just add an intro and outro, in the future it can be improved to create shorts, add subtitles etc). See [editor/README.md](editor/README.md).
   - [x] Custom HUD over the gameplay that shows every player's boost. See [editor/README.md](editor/README.md).
- [x] Thumbnail and metadata creation. (at the beginning we the thumbnail using a frame of the main player touching the ball and the SSL logo, and the data we use a bank of phrases and the name of the player). See [metadata/README.md](metadata/README.md).
   - [ ] In the future we use AI to generate thumbnail and metadata and a new module that analyze the uploaded videos to grab the better performing ones).   
   - [x] An LLM on this PC writes the title and description from the player's stats: positive if they won, lightly teasing if they lost. See [metadata/README.md](metadata/README.md#the-title-and-description) and [llm/README.md](llm/README.md).
- [x] Uploader ( this one takes the output from the editor and uploads it to youtube). See [uploader/README.md](uploader/README.md).
- [x] Cleaner (this one takes the already uploaded videos and cleans all the leftover files on the PC or instance). See [cleaner/README.md](cleaner/README.md).

This architecture is thinked to work either just local or with multiple jobs running in the cloud fully automated.

IDEAS:

- [x] ~~Record at 240 Fps if the computer allows at 2x game speed, then with ffmepg slow down to normal speed, tweack this to reduce recording times and optimize for 30FPS gameplay or 60.~~ Tested on 2026-12-03 and discarded: recording at 2x and 4x worked, but the game sound slowed back down to normal speed sounds bad, so renders stay at normal speed.
- [ ] What else can we add to the custom HUD?.
PoC:
- [x] Completed
- [ ] Longer videos of 2, 3 or 4 matches per pro player (we can set a mode of long videos, and if the flag of long videos is true and on DB there are 1 or more players with 3 or more videos on ready or downloaded or rendered then the orchestrator will use those to create a long video with all 3 or 4 videos one after the other).
- [ ] Autohighlights, the part that makes sense following the repo name haha, the flow would be as follows, add a column on DB to each video (used-for-highlights true or false), with this we dont re use the same video for another highlights videos, at the start do just the moments before a goal and the goal (so that it can be automated), on the renderer always if the proplayer main in the video does a goal then mark that time and add it to an array of times in DB like [1:55, 3:32...], so later a highlihgts job will just go in DB and look for a range of dates where used-for-highlits is false and that the array of times has values, and it will grab those clips from the videos and put them on a highlights video one after another, this videos can be done weekly at first with a tile like "best goals of the month" or somethings like that.
this same logic will be used for the shorts, reels or tiktok creator (just with the extra step of editing on vertical a cutted version, and not using all the hightlights it can use just one) (for this one I think we can better use a new DB table that can also be usefull for hightlihts), so the renderer will add a new columnd to this new table, the highlights will just query per date range and use those mark it as 'used for highlights' and then the shorts job will use it and mark it as "used for shorts"
