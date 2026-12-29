# Metadata

One-shot job that gives one `edited` video its YouTube thumbnail, title and description. The uploader only takes videos that have them. With `--shorts-only`, it gives one rendered short its text and its package, ready to upload, instead (see [Shorts](#shorts)).

A video joins several matches of one player, all of one playlist, and the best one goes first (see the [editor](../editor/README.md)). The title and the thumbnail come from that first match, and the description lists every match.

On each run it:

1. Loads the badge, `<folders.assets>/<badge>`, with `badge` from `[metadata]` in `settings.toml`, and trims the transparent margin around it.
2. Takes the oldest `edited` video that has no title yet, and locks its row until the run ends. Rows locked by another metadata job are skipped.
3. Reads how long each match's render is, `<folders.renders>/<ballchasing_id>.mp4`, for the description. Then reads the POV log the renderer saved next to the first match's render, `<folders.renders>/<ballchasing_id>.pov.csv`, and picks the thumbnail's moment from it (see [the moment](#the-moment)). If that match has none, it tries the next one.
4. Cuts that frame out of the match's render, `<folders.renders>/<ballchasing_id>.mp4`, which has no boost HUD or intro on it. The frame is zoomed `zoom` times on the car and the ball (1.5 in the example), which leaves out the game's scoreboard and boost meter, and scaled to `thumbnail_width` x `thumbnail_height` (1280x720 in the example).
5. Draws the thumbnail with headless Chromium, in the channel's language: the frame, with the badge and the player's name (see [the name](#the-name)) in a band across the top. The page is the editor's `overlays/thumbnail.html`, so it has the videos' look (see the editor's [overlays](../editor/README.md#overlays)).
6. Saves it as `<folders.thumbnails>/<video id>.png`. It is drawn in the work folder `<folders.thumbnails>/.partial/<video id>/` first, then moved there once complete, and the work folder is deleted.
7. Records the thumbnail in `video_files`, for the [cleaner](../cleaner/README.md), and stores the title and the description (see [the title and description](#the-title-and-description)), then prints the POV player, the moment, the title, the description and how long it took.

If there is no such video, it prints a message and exits without error.

## The moment

The POV player is in the air, the ball is in front of their car, and they are about to hit it. It is the frame the game drew where all of these hold, and the car is the highest. The numbers are `[metadata.moment]` in `settings.toml`; the ones below are the example's:

- The car is off the ground and the walls, at least 300 units high (`min_air_height`). A car on the ground is about 17 high.
- The ball is 200 to 900 units from the car, centre to centre (`min_ball_distance`, `max_ball_distance`), at most 40 degrees off where the car's nose points (`max_front_degrees`).
- The car comes within 220 units of the ball (`contact_distance`) in the next 0.5 s (`hit_window_seconds`): it hits it.
- Seen through the camera, the car and the ball both show whole in the zoomed frame, below the name's band, and the car covers at most a sliver of the ball (`max_car_over_ball`).

If the player never does that in the air, the same rules without the first one pick a hit on the ground or a wall. If they never do that either, the job looks in the video's next match.

The zoomed frame is centred across, which leaves out the boost meter. It slides up or down, between the bottom of the scoreboard and the bottom of the frame, to where there is as much room above the car and the ball as below them.

The zoomed frame and the band are in `framing.py`.

### POV timeline

The renderer's plugin logs the POV player's car, the ball and the camera on every frame the game draws, about 240 times a second. The header is:

```
seconds_to_end,car_x,car_y,car_z,car_pitch,car_yaw,car_roll,car_on_ground,car_on_wall,ball_x,ball_y,ball_z,camera_x,camera_y,camera_z,camera_pitch,camera_yaw,camera_roll,camera_fov
```

- Times are counted back from the end of the render, like the boost timeline's.
- Locations are in Unreal units and rotations in UnrealRot (65536 per turn). `car_on_ground` and `car_on_wall` are 0 or 1. The camera's FOV is horizontal, in degrees.
- The car's fields are empty while it is out of play, and the ball's while there is no ball in play, as after a goal.

The job projects the car and the ball through the camera to see where they show in the frame.

## The name

The titles, descriptions, thumbnails and shorts, and the video's intro and boost HUD, give each player the name the scraper's list gives their account, in `players` of `[scraper]` in `settings.toml`: `Dark` for the player whose in-game name is `Mohammed`, say. A player who isn't listed keeps the name the game shows. The renderer stores each player's ballchasing account in `replay_players` for this. Of a match rendered before it did, only the video's player is known by their account.

`<` and `>` are dropped from a name, because YouTube does not allow them, and runs of spaces are squeezed. The list of matches and the shorts drop `#` too, so that a name never adds a hashtag.

## The title and description

An LLM writes them, on this PC (see [llm](../llm/README.md)), in `channel.language`. A video's matches are all of one playlist, `ranked-doubles` or `private`, and its text says only what is true of that kind of match (see [what is true of each kind](#what-is-true-of-each-kind)).

### The title

Each video's title is of one of two styles, drawn at random:

- **A fact title**, 1 time in `fact_title_one_in` of `[metadata]` (3 in the example). It says a fact of the video, with the name at most 2 words in, so that phones don't cut it off. The facts, from the most preferred:
  1. Another listed player of the first match: a rival, on the other team, or a teammate, on the player's, said with a word of `rival` or `teammate` in `[metadata.words]`, such as `contra` or `junto a`. Of several, one is chosen at random.
  2. A stat of the player's in the first match that reaches `[metadata.standout]` (5 goals, 5 saves or 10 flip resets in the example), always said to be of one match, with a word of `one_match` such as `una partida`, as it isn't the whole video's. Or that the first match went to overtime, with a word of `overtime`.
  3. The video's format: its kind of match, `{mode}`, and how many matches it has. Every video has it.
- **A hook**, the other times. It grabs attention at once without a fact, such as `Zen demuestra por qué es el mejor del mundo`, with the name anywhere.

And of one of two tones:

- **A good match**, when the player won their first match, their best one: positive, in the style of `[metadata.titles]`.
- **A bad match**, when they lost or drew it, and so every match of the video: light teasing about the match, in the style of `[metadata.bad_titles]`.

Whether they won is `on_winning_team` of the player in `pro_players`, which the scraper took from ballchasing. `title_ending`, ` | Rocket League`, is added when the title stays within YouTube's 100 characters. A title of up to 70 characters with it isn't cut off on phones, so those are preferred.

### The description

A text for the viewer, on what they can learn from the player, that ends with the call to follow the channel, in the style of `learning`:

> Si quieres aprender a jugar como un PRO, mira cómo Dark se posiciona, rota y decide cada jugada en ranked 2v2.
>
> Síguenos y no te pierdas ningún video: hoy es Dark, mañana puedes ser tú 🔔

It promises what any professional can teach, such as positioning, rotations and decisions, and what the player's stats in the first match prove: finishing, from the standout goals, defending, from the standout saves, and flip resets, from one. Then the job adds the list of the video's matches, in the order they play:

```text
Partidas:
0:00 Partida 1: Dark, Atow vs. Zen, Vatira (noviembre de 2026)
5:13 Partida 2: Dark, Atow vs. Zen, Vatira (noviembre de 2026)
```

Each line is a `match_line` under `matches_heading`: when the match starts in the video, its teams, the player's first, and the month, of `months`, and year it was played, in UTC. Never the score. The editor joins the renders whole, so a match starts when the renders before it end, rounded up so that a click lands in it.

### What the LLM is told

That the video has several whole matches of its kind, said in English in the code (ranked 2v2 matches in SSL, or 2v2 matches of SSL players in a private lobby, which weren't ranked and nothing says were of a tournament or a scrim), what `{mode}` becomes, and the kind's `banned_words`. The style and the tone, with 8 example titles of them chosen at random: hooks, or the titles of the video's facts. For a fact title, the facts, from the best, and the words of `[metadata.words]`. The skills the learning text can promise, with the stats that prove them, and `learning` as an example.

It is never told the score or who won, so it can't give them away. It is never told a name either: it writes `{name}`, and `{rival}` or `{teammate}` in a fact title, and the job puts the names there. So it can't misspell a name, and a name can't give it orders. A title's numbers are placeholders too, such as `{goals}`.

### What is checked

It writes 5 titles and a learning text each time. A title can't be used if it:

- doesn't have `{name}` exactly once, or has a placeholder its style can't have, another brace, `<`, `>`, a number of its own or a link
- is a fact title that says none of the video's facts as `[metadata.words]` says them: a rival without a rival word, or with a teammate word, a stat not said to be of one match, or overtime when there was none. Or it has more than 2 words before the name
- is longer than 100 characters with the names
- has one of `banned_words` in `[metadata.llm]`: words that tell who won, insults, moves no video's data can show, and words such as `nuevo` or `reciente`, as a match may be old. Or one of the kind's `banned_words`, such as `ranked` or `SSL` for a private lobby
- copies an example, but for one word at most

The kind of match written out, as `mode` says it, counts as `{mode}`: the LLM often writes `ranked 2v2` itself.

Of the titles that can be used, those one word or less from a title the player already had, changed, added or left out, are left out. If that leaves none, the job asks again. Of the rest, it takes those of the most preferred facts, then those that fit 70 characters with the ending, and picks one at random.

The learning text follows the same rules, except that it can have the name any number of times or not at all, and `{mode}`. Its only numbers are those of the stats it was told, each in a sentence that says it is of one match. With the list of matches, the description is up to 5,000 bytes.

The checks can't tell a wrong sentence from a right one: a number in words or a clumsy phrase gets through.

### When it writes nothing usable

If the learning text or all 5 titles can't be used, the job asks again, up to `retries` times in `[metadata.llm]`. If Ollama gives no answer, it waits 5 s before each retry. After the last one, the title is one of the settings' titles of the match's tone and the video's style: a hook, or a title of the most preferred facts that has one the player didn't have yet, one word or more apart. Once they all had one, a title is used again. The description is `learning` and the list of matches. The job saves why in the video's `warning`, which the orchestrator shows, and the video goes on as usual. A match without stats goes straight there.

### What is true of each kind

`[metadata.ranked]` and `[metadata.private]` say what the texts can say of the matches of each playlist: `mode`, the kind of match where a text has `{mode}`, such as `ranked 2v2` or `SSL 2v2`, the `banned_words` that would be false of them, and the hashtags of their shorts. A private match is a 2v2 of SSL players, so its text is as a ranked one's, `SSL` and `#SSL` included, but never says `ranked`, as it wasn't. ballchasing doesn't say whether it was of a tournament or a scrim, so the text never says so, nor `final`. The settings' texts are for both kinds: they can't have the banned words of either, and say what only one can with `{mode}`.

## Shorts

`--shorts-only` gives the oldest `rendered` short (see the [editor](../editor/README.md#shorts)) its text for YouTube Shorts, Instagram Reels and TikTok, and its package, then marks it `ready`. The [uploader](../uploader/README.md#shorts) puts it on YouTube, and you post it on the other two. Each match of a video has its own short, so a video gives up to 4, each packaged on its own run. It takes a rendered short whatever became of its match's video since, even failed, uploaded or cleaned, or if its match left it. It never touches the videos, and a normal run never touches the shorts. With shorts off, it exits with code 78. The [orchestrator](../orchestrator/README.md#shorts) runs it on every rendered short, and with `--job shorts_metadata` on one. It can pass `SKIP_SHORTS`, the IDs of shorts separated by commas: those are left alone, so a short that can't be packaged for now doesn't hold back the ones after it. A value that isn't a list of IDs exits with code 78.

On each run it:

1. Takes the oldest `rendered` short, and locks its row as a run does a video.
2. Writes its text (see [the shorts' text](#the-shorts-text)) and saves it in the short's `metadata`, as `metadata.json` holds it (see [the package](#the-package)), unless an earlier run saved it. That is committed at once, so whatever happens next, every run makes the same package.
3. Takes the short again, and checks its video, `<folders.shorts>/rendered/<short key>/short.mp4`: it has the bytes the editor measured, and ffprobe reads it at the size it was made. It writes `metadata.json` and `metadata.txt` next to it, and moves that folder to `<folders.shorts>/ready/<short key>/` in one step. The video is never copied or encoded again.
4. Sets the short `ready`, with its package's folder and its video's new place, then prints the short, its match, its goals, the title, the package's folder and how long it took.

If there is no rendered short, it prints a message and exits without error. Nothing deletes the packages, even once the uploader put them on YouTube, and as many as you leave stay in `ready/`. If you delete one before its upload, it is never uploaded.

### The shorts' text

The LLM writes 5 titles and a caption in `channel.language`. The titles are hooks that stop the scroll: bold and a bit provocative, never mean. The caption is a short text on what the viewer can learn from the goals, with the call to follow the channel. It is told that the short shows goals from one match of its kind, what `{mode}` becomes and the kind's `banned_words` (see [what is true of each kind](#what-is-true-of-each-kind)), and only that `{name}` scored them and how many there are, with 8 example titles for that kind of short and the `caption` of `[metadata.shorts]` as examples. The job then:

- Picks one of the titles that can be used at random, and leaves out those of earlier shorts if it can. The full videos' titles don't count.
- Puts the name in (see [the name](#the-name)): the one the scraper's list gives the player, else the POV player's in-game name in the short's match, else the player of the video the match is in, without `<`, `>` or `#`. A name longer than `max_name_length` (16 in the example) shows in the title as `name_stand_in`, `un PRO`, with a capital at the start: `Un PRO ...`. The caption keeps the full name.
- Builds each platform's text, with a blank line between its parts:
  - **YouTube**: the title, and a description of the caption and `youtube_hashtags` of the match's kind.
  - **Instagram** and **TikTok**: one caption of the title, the caption and `instagram_hashtags` or `tiktok_hashtags` of the match's kind.

The titles have `{name}` exactly once, and no other brace but `{mode}`, `<`, `>`, link, score or banned word, of the LLM or of the match's kind, and copy no example, but for one word at most. The goals are the only number they may give. The caption is checked as the learning text is. `banned_words` also holds the claims no short can back up, such as `doble toque`, `remontada` or `récord`. On top of that:

- No `#`: hashtags come only from the settings, at most 4 per platform.
- Each platform's text fits: the title 100 characters, the YouTube description 5,000 bytes, and the Instagram and TikTok captions 2,000 characters, counted as TikTok does, with an emoji as 2.

As with the videos, the job asks again up to `retries` times. After the last one, the title is one of the settings' phrases for that kind of short, `one_goal_phrases` or `several_goals_phrases`, with `{goals}` and `{mode}` filled in. It leaves out those of earlier shorts if it can, and the caption is `caption`. The log shows a `Warning:` line with why. The settings are checked to fit every platform with the longest names a title shows and each kind's mode and hashtags, so this text fits.

### The package

`<folders.shorts>/ready/<short key>/` holds:

- `short.mp4`: the editor's video.
- `metadata.json`: where the short comes from, and its text for each platform.
- `metadata.txt`: the text to copy and paste. Under `YouTube Shorts`, the title and the description, then the caption under `Instagram Reels`, and under `TikTok`.

Both text files are made from the text saved in the DB, so every run writes them the same, byte for byte. They hold no account IDs and no paths. `metadata.json`, in version 2:

| Field | What it holds |
|---|---|
| `version` | `2`: the format's version. Version 1 was for one short per video, and is never made now |
| `short_key` | The short |
| `match.ballchasing_id` | Its match's replay on ballchasing.com |
| `video_id` | The video its match was in when its text was written, or `null` if it was in none |
| `player.name` | The name its text uses |
| `language` | `channel.language` |
| `video` | `file` (`short.mp4`), and its `width`, `height`, `fps`, `duration_seconds` and `size_bytes`, as the editor measured them |
| `goals` | How many goals it has |
| `plays` | Each play in the order it plays: its `order` from 1, its `goal` (its `order` among the match's goals, and its `replay_frame`), and its `start_seconds`, `goal_seconds` and `end_seconds` in the match's render |
| `youtube` | `title`, `description` (with the hashtags at its end) and `hashtags` |
| `instagram`, `tiktok` | `caption` (the title, the caption and the hashtags) and `hashtags` |

### When a short fails

- **The short's own fault**: its video changed since it was made (another size, in bytes or pixels, or ffprobe can't read it), its folder holds other files, `ready/` has a folder by its key that isn't its package, its player's name has nothing to show, its match has no POV player and is in no video, or no playlist of `[metadata.ranked]` and `[metadata.private]`, or the settings' text doesn't fit. It's set to `failed`, with `failed_stage = metadata` and the reason in `error`, and the log shows a `Warning:` line. Its files stay where they are, and the job exits without error. `attempts` stays the editor's count of render tries.
- **Its video is missing**, and there is no package: the job exits with code 78 and the short stays `rendered`. A wrong `folders.shorts` looks the same.
- **ffprobe was stopped by a signal**, such as when memory runs out: code 75. **A disk or DB error**: code 78. The short stays `rendered`.
- **The job is stopped after the move but before the DB**: the next run finds the package in `ready/`, checks that its video has the bytes the editor measured and that its text files are those the saved text gives, and sets the short `ready`.

## Tops

`top_metadata.py` gives the edited video of a "Top 20 goals" (see the [DB](../db/README.md#tops)) its title, description and thumbnail. No LLM writes them: the texts are those of `[metadata.top]` in `settings.toml`. The [orchestrator](../orchestrator/README.md#top-goals) runs it once the video is made. To run only this part, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job top_metadata
```

1. It takes the unfinished top. It never picks one, or changes its goals or its video. If there is none, or it lacks goals or its video, or it already has its thumbnail, it says so and exits with 0. To make them again, delete the thumbnail and run the job again. The [editor](../editor/README.md#tops) making the video again clears them.
2. **The title** is `title`, with the top's own number in the series as `{number}`, so making it again keeps it: `Mejores goles de la semana #1 | rocket league compilation`.
3. **The description** is `intro`, a `goal_line` per goal in the order they play, from the last place to the first, and `call`. Each line starts with when the goal starts in the video, rounded up so that a click lands in it: `0:41 Top 19: Zen`. The names are those of [the name](#the-name), without `<`, `>` or `#`.
4. **The thumbnail** shows the goal in first place, `thumbnail_seconds_before` before the ball goes in, from its slow-motion replay: the director camera has none of the game's HUD, so it isn't zoomed. That camera can follow another car than the scorer. The page is the editor's `overlays/top_thumbnail.html`, with the badge and `thumbnail_top`, `thumbnail_title` and `thumbnail_number`. YouTube refuses thumbnails over 2 MB, so one too big is drawn again a bit smaller until it fits.
5. It saves the thumbnail as `<folders.thumbnails>/top-<top ID>.png`, then the three in the DB.

### Chapters

YouTube makes chapters of the times in the description when, as [its help](https://support.google.com/youtube/answer/9884579) said in December 2026, the first one is 0:00, there are at least 3, they go up, and each chapter lasts at least 10 s. A channel with an active strike gets none. So each goal of a top gets its own chapter, and:

- A goal under 10 s shares the chapter of the next one, on one line: `0:40 Top 19: Daniel + Top 18: Zen`. The last ones, if too short, share the chapter before. The job prints which ones did. This counts the whole seconds the description shows, as YouTube reads them. The goal in first place counts without the end card that follows it.
- If fewer than 3 chapters are left, the job warns that YouTube will show none, and goes on.
- `intro`, `call` and `goal_line` can't have a time of their own, such as `0:30`.

`chapters.py` groups the goals.

### Failures of a top

The orchestrator refuses settings whose texts wouldn't fit YouTube's 100 characters and 5,000 bytes, with `top.goals` goals and the longest names. If a top's texts still don't fit, as when it was picked with more goals, or a name has nothing a text can show, or ffmpeg can't read the replay, the job says why and exits with code 1. A missing replay or badge exits with 78, and headless Chromium failing with 75. Nothing is written to the DB then.

Its `--check` connects to the DB, and checks the badge and that it can write to `folders.thumbnails`.

## Failures

- **No match of the video has a moment for the thumbnail**: the player never hits the ball with it in front of their car and in the frame, or the POV log is missing or broken (not a UTF-8 CSV file, or a row that is not a POV sample, such as a camera FOV outside 0 to 180). The video is set to `failed`, with what was wrong with each match in its `error` column, and the job exits with code 1. Its replays stay used: see [how to use them again](../db/README.md#use-a-replay-again).
- **ffprobe cannot read a match's render**: the description needs every match's length, so the video is set to `failed`, as above.
- **A match has no POV player or no date, the matches aren't all of one playlist of `[metadata.ranked]` and `[metadata.private]`, or the player's name is too long for any title**: the video is set to `failed`, as above. The text is written before the thumbnail is saved, so none of these leaves a thumbnail behind.
- **ffmpeg cannot cut the frame out of the render**: the video is set to `failed`, with the end of ffmpeg's output in its `error` column.
- **The LLM can't be reached, or writes nothing usable**: the video doesn't fail (see [above](#when-it-writes-nothing-usable)).
- **Anything else**: nothing is written to the DB, so the video stays as it is. The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): headless Chromium fails, or ffmpeg was stopped by a signal, such as when memory runs out. The [orchestrator](../orchestrator/README.md) tries again after a wait.
  - **78** (setup): a render or the badge is missing, the badge is invalid, the disk fills up while ffmpeg writes, a setting is missing, or a disk or DB error.
- **The job is killed mid-run**: the DB rolls the claim back. The next run of that video clears its leftover work folder.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). Set `[metadata]`, `[metadata.llm]`, `[metadata.moment]` and, for the shorts, `[metadata.shorts]` in `settings.toml` (see the [orchestrator's settings](../orchestrator/README.md#settings)). `folders.renders` is where the renderer saves its videos and logs, and `folders.thumbnails` sets where the thumbnails go: `data/thumbnails` at the repo root in the example, which is ignored by git.
2. Put the SSL badge as `ssl.png`, or the name in `metadata.badge`, in `folders.assets`: `data/assets` at the repo root in the example. It is a PNG with a transparent background. It is not in git: add a picture you are allowed to use.
3. The orchestrator starts the DB (see `db/README.md`) and the LLM (see `llm/README.md`) before it runs the job, which joins their `autohighlights` network.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job metadata
```

The image installs ffmpeg, Playwright's headless Chromium (with the fonts it needs for names in other scripts) and the shared [`common`](../common/README.md) package. It takes the editor's `overlays` folder as an extra build context, at the same place relative to the job as in the repo. It mounts `folders.renders` and `folders.assets` read-only, and `folders.shorts`, which `--shorts-only` writes to.

The [orchestrator](../orchestrator/README.md) runs it once per video of its batch, and passes it its settings and folders. It refuses to run without them.

## Check

To check the setup without making any thumbnail, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job metadata --check
```

It reads its settings, makes sure the badge in `folders.assets` is a valid SSL badge, as a run does first, and connects to the DB, then prints `Ready:`. It doesn't ask the LLM anything: the orchestrator starts it first, and with `--check` stops if it can't. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give. The orchestrator runs this check before each run.

With `--shorts-only` too, it checks instead that shorts are on, that it can connect to the DB, and that it can write to `folders.shorts`. It doesn't need the badge.

## Tests

The tests check the phrases and what the LLM writes, with a fake in its place, pick moments from made-up flights at the ball, cut frames out of short generated videos, draw the page with Playwright's Chromium, and package a short generated video on a fake DB. They need `ffmpeg` and `ffprobe` on the PATH. From the `metadata` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/playwright install --with-deps chromium-headless-shell
.venv/bin/python -m pytest
```
