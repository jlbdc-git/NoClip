# Real YouTube verification (Milestone B)

This is the **manual, real-account** procedure. It is the only step that can
prove the live integration; sandbox tests cannot. Nothing here asks you to
paste a client secret or token into chat.

## What the app needs

1. A Google Cloud project with the **YouTube Data API v3** enabled.
2. An OAuth **Desktop app** client (Client ID + Client secret).
3. A YouTube channel on the Google account you will test with. A **private**
   test upload is used, so the channel can be new/unlisted.

The requested scopes are
`youtube.upload youtube.readonly yt-analytics.readonly openid email profile`.
`youtube.upload` is needed for the private test upload;
`youtube.readonly` identifies the channel and video state;
`yt-analytics.readonly` reads real channel/video metrics. A grant created by
an older upload-only build is reported as stale and must be reconnected. No
mock or loopback response is accepted as proof of live analytics.

## Steps

1. Open NoClip → **Publishing**. The page says "Not connected" and explains
   why if no client is configured.
2. In **Settings → YouTube OAuth client**, paste the Desktop client ID and
   secret. (Stored with Windows DPAPI, CurrentUser; never in `settings.json`.)
3. Click **Connect**. The system browser opens Google's consent screen for
   upload, read-only channel metadata and read-only analytics. Approve it.
4. The page must show **Connected** plus the correct channel name and account
   email. If it does not, stop: the rest is not verified.
5. Open a project with a completed render. In **Review & Approval**, approve
   the clip (or use the explicit "Publish without approval" override and note
   that it was recorded).
6. **Publishing → Publish a render**: choose the render, set title,
   description, tags, category, language; keep privacy **Private**; optionally
   choose a custom thumbnail from the project's Assets.
7. Publish. The **Publication history** row must progress
   `QUEUED → UPLOADING → UPLOADED → PROCESSING`. It becomes `PUBLISHED` only
   after YouTube reports processing complete (and, for a scheduled upload,
   only after the chosen local time, shown as `SCHEDULED` until then).
8. Copy the `https://youtu.be/<id>` link and open it signed in as the channel
   owner: check the title, description, privacy and thumbnail.
9. Restart NoClip. The same row, video id, channel and state must be present.
10. Press **Retry** if the row is failed/interrupted. The engine asks YouTube
    about the recorded upload session before sending anything; a confirmed
    video must never be uploaded twice.
11. For scheduling: choose **Schedule** (local date/time), publish, and check
    the video shows as Scheduled/Private on YouTube until that instant. A
    scheduled upload cannot be public early.

## What to record for the milestone

| Check | Expected |
|---|---|
| OAuth connect | Connected, correct channel |
| Upload | Real video id returned |
| Title/description | Match exactly |
| Privacy | Private (unless changed) |
| Thumbnail | Visible on YouTube after the confirmation |
| Schedule | `SCHEDULED` locally, private remotely until the instant |
| Processing | Reconciled via `publish.poll`, never assumed |
| Restart | Record survives intact |
| Retry | No duplicate video |
| Auth failure | Revoke access → status becomes reconnect-required, no upload |
| Analytics scope | Connected grant includes `yt-analytics.readonly` |
| Analytics sync | `Creator analytics` shows real views/likes/comments and dated snapshots |
| Analytics recovery | Quota/auth failure is surfaced; prior snapshots are retained, never zeroed |

## If it fails

The engine surfaces the HTTP status and Google's message on the publication
row (`error.code`, `error.message`). Quota exhaustion (`quotaExceeded`), an
unverified-project restriction, or a channel without thumbnail permission are
all reported as failures — never as success. Report the exact code; do not
retry blindly.
