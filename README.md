


JOBS:

- [x] Scrapper (the one that looks for the plays on ball chase) will need the username of the player (or unique id) and a date range. See [scraper/README.md](scraper/README.md).
- [x] Container DB (just a DB to save the status of each job so that every job can resume an in progress job in case of an unexpected failure or shutdown). See [db/README.md](db/README.md).
- [x] Downloader (the jobs that grabs the jobs from the DB with a 'ready' status, downloads it and puts it on 'downloaded'). See [downloader/README.md](downloader/README.md).
- [x] Renderer (the main and complex thing) (This one is an automation of rocket league to grab the file from ballchasing as input and output a video ready to be edited). See [renderer/README.md](renderer/README.md).
- [x] Editor (this one edits the video, for now it should just add an intro and outro, in the future it can be improved to create shorts, add subtitles etc). See [editor/README.md](editor/README.md).
   - [x] Custom HUD over the gameplay that shows every player's boost. See [editor/README.md](editor/README.md).
- [x] Thumbnail and metadata creation. (at the beginning we the thumbnail using a frame of the main player touching the ball and the SSL logo, and the data we use a bank of phrases and the name of the player). See [metadata/README.md](metadata/README.md).
   - [ ] In the future we use AI to generate thumbnail and metadata and a new module that analyze the uploaded videos to grab the better performing ones).   
- [x] Uploader ( this one takes the output from the editor and uploads it to youtube). See [uploader/README.md](uploader/README.md).
- [x] Cleaner (this one takes the already uploaded videos and cleans all the leftover files on the PC or instance). See [cleaner/README.md](cleaner/README.md).

This architecture is thinked to work either just local or with multiple jobs running in the cloud fully automated.

IDEAS:

- [x] ~~Record at 240 Fps if the computer allows at 2x game speed, then with ffmepg slow down to normal speed, tweack this to reduce recording times and optimize for 30FPS gameplay or 60.~~ Tested on 2026-12-03 and discarded: recording at 2x and 4x worked, but the game sound slowed back down to normal speed sounds bad, so renders stay at normal speed.
- [ ] What else can we add to the custom HUD?.
PoC:
- [x] Completed
