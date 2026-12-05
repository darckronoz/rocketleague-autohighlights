# Privacy Policy

Effective December 5, 2026.

Rocket League Auto Highlights is a personal, self-hosted tool. Its only user is the owner of the YouTube channel it uploads to. It turns public Rocket League replays from [ballchasing.com](https://ballchasing.com) into highlight videos and uploads them to that channel.

## What it accesses

When the channel owner signs in with Google, the app asks for two YouTube permissions:

- `youtube.upload`: to upload videos and set their thumbnails.
- `youtube.readonly`: to check whether YouTube has finished processing each uploaded video.

It does not read, change or delete anything else on the account or channel.

## How data is stored and used

- The sign-in refresh token is stored only on the owner's own machine, in a local configuration file. It is never sent anywhere except to Google to sign in.
- The IDs, titles and publish times of uploaded videos are stored in a local database on the owner's machine to track each upload.
- No data is sold, shared with third parties or used for advertising or analytics. The app only talks to YouTube and Google's sign-in service, and downloads public replays from ballchasing.com.

## Revoking access

You can remove the app's access at any time from your [Google Account permissions](https://myaccount.google.com/permissions). Deleting the local configuration file and database removes all stored data.

## Google and YouTube

This app uses YouTube API Services. By using it you agree to the [YouTube Terms of Service](https://www.youtube.com/t/terms). Google's handling of your data is covered by the [Google Privacy Policy](https://policies.google.com/privacy).

## Contact

Questions about this policy: open an issue at <https://github.com/darckronoz/rocketleague-autohighlights/issues>.
