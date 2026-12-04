# Uploader

One-shot job that uploads the video of one `edited` match to YouTube, scheduled to go public in the next free publish slot, then marks the match `uploaded`. A scheduled video counts as uploaded: there is no `scheduled` or `published` status.

On each run it:

1. Takes a DB lock, so only one uploader runs at a time and two never pick the same slot. If another uploader holds it, it prints a message and exits without error.
2. Takes the oldest `edited` match that has a `video_title` and a `video_description`. Those come from the [metadata job](../metadata/README.md), with the thumbnail; a match without them waits. A match whose upload already started comes first. If its thumbnail, `<THUMBNAILS_HOST_DIR>/<ballchasing_id>.png`, is missing, it exits with an error before uploading anything.
3. Picks the publish slot: the first free one at least `UPLOAD_MIN_LEAD_MINUTES` (default 120) after now. The slots are the times in `UPLOAD_SLOTS` (default `12:00,15:00,18:00,20:00,22:00`), every day, in `UPLOAD_TIMEZONE` (default `America/Bogota`). There is no limit on how far ahead: a backlog fills the following days and weeks. The lead time covers the upload and YouTube's HD processing. YouTube publishes a video whose time has already passed straight away.
4. Opens a YouTube resumable upload session with the title, the description and the publish time. It saves the session and the slot in `upload_session_uri` and `publish_at` before sending any bytes.
5. Uploads `<EDITS_HOST_DIR>/<ballchasing_id>.mp4` in one request and prints every 10% sent. Server errors and dropped connections are retried up to 10 times with exponential backoff, each time from the byte YouTube says it has.
6. Saves the video's ID in `youtube_video_id` as soon as YouTube returns it, so the match is never uploaded twice.
7. Sets the thumbnail the metadata job made for the match.
8. Sets the match to `uploaded`, then prints the video's link, its publish time and how long it took.

If there is no such match, it prints a message and exits without error.

Every video is uploaded with these settings:

| Setting | Value |
|---|---|
| Privacy | `private`, with `publishAt` set to the slot. YouTube makes it public then. |
| Category | Gaming (20) |
| Language | `es` |
| Made for kids | no |
| Altered or synthetic content | no |
| License | standard YouTube |
| Embeddable | yes |
| Notify subscribers | yes, when it is published |

An upload costs 1 unit of the project's upload quota (100 a day) and setting the thumbnail 50 of its 10,000 daily units. Both reset at midnight Pacific time.

## Failures

- **YouTube refuses the title or description** (`invalidTitle`, `invalidDescription`): the match is set to `failed`, with the reason in its `error` column, and its slot is freed. The job exits with code 1. The DB already rejects titles over 100 characters, descriptions over 5000 bytes and `<` or `>` in either.
- **Any other YouTube error** (quota or channel upload limit reached, no permission, thumbnail refused), **a sign-in, network or disk error, or the video or its thumbnail is missing**: nothing is written to the DB, and the job exits with code 1 with the reason. The next run takes the same match and continues where this one stopped:
  - before the video is complete, it resumes the saved upload session;
  - once YouTube has the video, it only sets the thumbnail.
- **The job is killed mid-upload**: the next run asks YouTube how much of the video arrived and sends the rest. If the session expired or its publish time has passed, it starts a new upload with a new slot. YouTube only creates a video when an upload completes, so the unfinished one leaves nothing behind.
- **`YouTube sign-in failed`**: the refresh token expired or was revoked. Run `authorize.py` again (see Setup). Tokens expire after 7 days while the consent screen is in **Testing**, and after 6 months without use.

## Setup

1. Fill in the `POSTGRES_*` variables in the `.env` file at the repo root (see `.env.example`). `EDITS_HOST_DIR` is where the editor saves its videos, and `THUMBNAILS_HOST_DIR` where the metadata job saves its thumbnails.
2. Start the DB (see `db/README.md`). The uploader joins its `autohighlights` network.
3. In the [Google Cloud console](https://console.cloud.google.com/), with the Google account that owns the channel:
   1. Create a project and enable **YouTube Data API v3** in it.
   2. Set up the OAuth consent screen (Google Auth Platform) with the **External** audience, then **publish the app** so its status is **In production**. In Testing, the refresh token stops working after 7 days. The app does not need Google's verification to upload to your own channel. Sign-in shows a "Google hasn't verified this app" warning, which you can continue past.
   3. Create an OAuth client ID of type **Desktop app**. Put its client ID and secret in `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in `.env`.
4. Make sure the channel can use custom thumbnails (YouTube Studio → Settings → Channel → Feature eligibility). Without it, setting the thumbnail fails with `forbidden`.
5. Sign in once. From the `uploader` folder:

   ```bash
   docker compose --env-file ../.env run --rm --build -p 127.0.0.1:8080:8080 uploader python authorize.py
   ```

   Open the URL it prints, sign in with the channel owner's account, pick the channel, and allow access to upload videos. The only scope it asks for is `youtube.upload`. Then put the `YOUTUBE_REFRESH_TOKEN=...` line it prints in `.env`.
6. Optionally change `UPLOAD_TIMEZONE`, `UPLOAD_SLOTS` and `UPLOAD_MIN_LEAD_MINUTES` in `.env`.

## Run

From the `uploader` folder:

```bash
docker compose --env-file ../.env run --rm --build uploader
```

The image installs `google-auth`, `google-auth-oauthlib` (for `authorize.py`) and the shared [`common`](../common/README.md) package. It mounts `EDITS_HOST_DIR` and `THUMBNAILS_HOST_DIR` read-only.

## Tests

The tests check the publish slots and run the YouTube client against a fake YouTube upload server that follows the resumable upload protocol. They need no Google account. From the `uploader` folder:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e ../common
.venv/bin/python -m pytest
```
