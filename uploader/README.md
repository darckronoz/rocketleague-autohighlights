# Uploader

One-shot job that uploads one `edited` video to YouTube, scheduled to go public in the next free publish slot, and sets its thumbnail. A later run marks it `uploaded` once YouTube has finished processing the video. From then on its files and those of its matches are not needed, and the [cleaner](../cleaner/README.md) deletes them. A video scheduled to go public later still counts as uploaded: there is no `scheduled` or `published` status.

On each run it:

1. Takes a DB lock, so only one uploader runs at a time and two never pick the same slot. If another uploader holds it, it prints a message and exits without error.
2. Asks YouTube, in one request per 50 videos, how processing went for every video whose upload and thumbnail an earlier run finished:
   - `processed`: sets the video to `uploaded`.
   - still processing: leaves it for a later run.
   - `failed`, `rejected` or `deleted` (YouTube no longer has it): sets the video to `failed` with YouTube's reason in `error`, and frees its slot.
3. Takes the oldest `edited` video that has a title and a description and whose thumbnail is not set yet. Those come from the [metadata job](../metadata/README.md), with the thumbnail; a video without them waits. A video whose upload already started comes first. If its thumbnail, `<folders.thumbnails>/<video id>.png`, is missing, it exits with an error before uploading anything.
4. Picks the publish slot: the first free one at least `min_lead_minutes` after now. The slots are the times in `slots`, every day, in `timezone`. These are `[uploader]` in `settings.toml`; the example has 120 minutes, `12:00`, `15:00`, `18:00`, `20:00` and `22:00`, and `America/Bogota`. There is no limit on how far ahead: a backlog fills the following days and weeks. The lead time covers the upload and YouTube's HD processing. YouTube publishes a video whose time has already passed straight away.
5. Opens a YouTube resumable upload session with the title, the description and the publish time. It saves the session and the slot in `upload_session_uri` and `publish_at` before sending any bytes.
6. Uploads `<folders.edits>/<video id>.mp4` in one request and prints every 10% sent. Server errors and dropped connections are retried up to `upload_retries` times (10 in the example) with exponential backoff, each time from the byte YouTube says it has.
7. Saves the video's ID in `youtube_video_id` as soon as YouTube returns it, so the video is never uploaded twice.
8. Sets the thumbnail the metadata job made for it, and sets `thumbnail_set`. The video stays `edited` while YouTube processes the video, until a later run's step 2.
9. Prints the video's link, its publish time and how long it took.

If there is no such video, it prints a message and exits without error, after step 2. If step 2 set any video to `failed`, the job exits with code 1 at the end.

Every video is uploaded with these settings, from `[uploader]` and `[channel]` in `settings.toml` (the example's values shown):

| Setting | From | Example |
|---|---|---|
| Privacy | always | `private`, with `publishAt` set to the slot. YouTube makes it public then. |
| Category | `category_id` | Gaming (20) |
| Language | `channel.language` | `es` |
| Made for kids | `made_for_kids` | no |
| Altered or synthetic content | `contains_synthetic_media` | no |
| Paid product placement | `paid_product_placement` | no. It is sent either way: without it, YouTube doesn't take the video as free of paid product placement |
| License | `license` | standard YouTube |
| Embeddable | `embeddable` | yes |
| Notify subscribers | `notify_subscribers` | yes, when it is published |

An upload costs 1 unit of the project's upload quota (100 a day), setting the thumbnail 50 of its 10,000 daily units and each processing check in step 2 1 unit. Both quotas reset at midnight Pacific time.

## Failures

- **YouTube refuses the title or description** (`invalidTitle`, `invalidDescription`): the video is set to `failed`, with the reason in its `error` column, and its slot is freed. The job exits with code 1. The DB already rejects titles over 100 characters, descriptions over 5000 bytes and `<` or `>` in either.
- **YouTube refuses the thumbnail image** (`invalidImage`): it tries it `thumbnail_tries` times in all, `thumbnail_retry_seconds` apart (3 times, 5 s apart, in the example). If YouTube still refuses it, the video goes public at its slot with a thumbnail YouTube picks. The reason goes in the video's `warning` column, and the job carries on as if the thumbnail were set.
- **YouTube no longer has the video when the thumbnail is set** (`videoNotFound`): the video is set to `failed` and its slot is freed. The job exits with code 1.
- **Any other error**: nothing about it is written to the DB. The next run takes the same video and continues where this one stopped:
  - before the video is complete, it resumes the saved upload session;
  - once YouTube has the video, it only sets the thumbnail.

  The exit code says what kind of error it was (see [common's exit codes](../common/README.md#exit-codes)):
  - **75** (temporary): the network, a timeout, HTTP 429 or 5xx, a rate limit (`rateLimitExceeded`), an upload that did not finish after its retries, an expired upload session. The [orchestrator](../orchestrator/README.md) runs it again after a wait.
  - **76** (YouTube limit): `quotaExceeded`, `uploadLimitExceeded` or `uploadRateLimitExceeded`. Nothing more goes up until the limit resets: the orchestrator stops uploading for the rest of its run.
  - **78** (setup): the sign-in failed, no permission (`forbidden`, `insufficientPermissions`) or any other YouTube error; the video or its thumbnail is missing; a missing or invalid setting; a disk or DB error.
- **YouTube can't process the video** (it reports it `failed` or `rejected`, or it was deleted from the channel): the video is set to `failed` with YouTube's reason, such as `rejected (duplicate)`, in `error`, and its slot is freed. The [cleaner](../cleaner/README.md) deletes a failed video's files, and its replays stay used. To make a new video of them, see [how to use them again](../db/README.md#use-a-replay-again).
- **The job is killed mid-upload**: the next run asks YouTube how much of the video arrived and sends the rest. If the session expired or its publish time has passed, it starts a new upload with a new slot. YouTube only creates a video when an upload completes, so the unfinished one leaves nothing behind.
- **`YouTube sign-in failed`** or **`insufficientPermissions`**: the refresh token expired, was revoked or lacks the `youtube.readonly` scope (tokens made before the processing check only have `youtube.upload`). Run `authorize.py` again (see Setup). Tokens expire after 7 days while the consent screen is in **Testing**, and after 6 months without use.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `folders.edits` in `settings.toml` is where the editor saves its videos, and `folders.thumbnails` where the metadata job saves its thumbnails.
2. The orchestrator starts the DB (see `db/README.md`) before it runs the uploader, which joins its `autohighlights` network.
3. In the [Google Cloud console](https://console.cloud.google.com/), with the Google account that owns the channel:
   1. Create a project and enable **YouTube Data API v3** in it.
   2. Set up the OAuth consent screen (Google Auth Platform) with the **External** audience, then **publish the app** so its status is **In production**. In Testing, the refresh token stops working after 7 days. The app does not need Google's verification to upload to your own channel. Sign-in shows a "Google hasn't verified this app" warning, which you can continue past.
   3. Create an OAuth client ID of type **Desktop app**. Put its client ID and secret in `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in `.env`.
4. Make sure the channel can use custom thumbnails (YouTube Studio → Settings → Channel → Feature eligibility). Without it, setting the thumbnail fails with `forbidden`.
5. Sign in once. From the `uploader` folder:

   ```bash
   docker compose -f compose.authorize.yml --env-file ../.env run --rm --build -p 127.0.0.1:8080:8080 authorize
   ```

   `compose.authorize.yml` needs only `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`, and neither the DB nor the settings.

   Open the URL it prints, sign in with the channel owner's account, pick the channel, and allow access to upload videos and to view the account. It asks for two scopes: `youtube.upload` to upload videos and set thumbnails, and `youtube.readonly` to check how YouTube's processing of each video went. Then put the `YOUTUBE_REFRESH_TOKEN=...` line it prints in `.env`.
6. Optionally change the schedule and the YouTube fields in `[uploader]` of `settings.toml`.

## Run

From the `orchestrator` folder on Windows (see [One job](../orchestrator/README.md#one-job)):

```powershell
.venv-win\Scripts\python run_pipeline.py --job uploader
```

The image installs `google-auth`, `google-auth-oauthlib` (for `authorize.py`) and the shared [`common`](../common/README.md) package. It mounts `folders.edits` and `folders.thumbnails` read-only.

The [orchestrator](../orchestrator/README.md) runs it once per video of its batch, and passes it its settings and folders. It refuses to run without them. It also runs it at the start of each run and after each batch when videos wait on YouTube's processing and none waits to be uploaded, so it marks `uploaded` the ones YouTube has finished and the cleaner can delete their files.

## Check

To check the setup without uploading anything, from the `orchestrator` folder:

```powershell
.venv-win\Scripts\python run_pipeline.py --job uploader --check
```

It reads its settings, connects to the DB, and signs in to YouTube: it gets a new access token with `YOUTUBE_REFRESH_TOKEN`, which uses none of the API quota, and makes sure the sign-in grants both `youtube.upload` and `youtube.readonly`. Then it prints `Ready:`. A problem ends it with the message and the [exit code](../common/README.md#exit-codes) a run would give, such as `YouTube sign-in failed` (see [Failures](#failures)). The orchestrator runs this check before each run.

## Tests

The tests check the publish slots and run the YouTube client against a fake YouTube server that follows the resumable upload protocol and answers `videos.list`. They need no Google account. From the `uploader` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
