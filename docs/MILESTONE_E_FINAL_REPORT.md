# NoClip — Milestone E Final Report: Creator Analytics

Date: 2026-11-10

## Status summary

| Area | Result | Evidence |
|---|---|---|
| Source audit before implementation | PASS | `docs/ANALYTICS_AUDIT.md` |
| YouTube Analytics read integration | PASS (sandbox-verified) | 12 engine tests with official response shapes |
| Durable historical snapshots | PASS | idempotency, atomic write, restart and deletion-preservation tests |
| Creator dashboard, trends, comparisons, insights | PASS | Flutter tests + clean `flutter analyze` |
| Background synchronization and retry classification | PASS | quota/auth/duplicate/restart tests |
| Non-regression | PASS | engine 784/784, Flutter 160/160 |
| Package isolation | PASS | 38/38 on final `LATEST_APPLICATION` |
| Packaged GUI acceptance | PASS | 133/133 from the exact final `NoClip.exe` |
| Real YouTube account retrieval | **BLOCKED** | no configured OAuth client/grant or publication ledger in this workspace |

**Milestone E is not marked fully complete.** The implementation and packaging
pass, but success criterion 1 — retrieval from a configured real YouTube
account — cannot be claimed without a user account. No mocked response is being
presented as live verification.

## Features implemented

### Real YouTube integration

- Reuses the existing OAuth/PKCE flow, DPAPI vault and `YoutubeService`.
- Requests the minimum read scopes in addition to the existing upload flow:
  - `https://www.googleapis.com/auth/youtube.readonly`
  - `https://www.googleapis.com/auth/yt-analytics.readonly`
  - existing `youtube.upload`, `openid`, `email`, `profile`
- Does **not** request monetary scope. Estimated revenue is reported as
  unavailable and is never fabricated.
- Reads channel identity/statistics and video metadata from the YouTube Data
  API, and reports from the YouTube Analytics API.
- Supports:
  - views
  - likes
  - comments
  - shares
  - estimated minutes watched
  - average view duration
  - average percentage viewed
  - subscribers gained/lost
  - audience retention (on demand, one selected video)
- Each metric group is requested separately. If YouTube rejects one group, the
  other groups remain usable and the rejected metrics stay `unsupported`.
- Missing, empty or malformed API values stay unavailable — never zero.
- Deleted/private/unavailable ledger videos are marked unavailable while all
  previous snapshots remain readable.

### Durable historical store

Path:

`<data_root>/analytics/youtube/analytics.json`

Stored data includes:

- channel id/title/thumbnail and public lifetime counters
- video id, title, thumbnail, publication date, privacy/availability
- associated NoClip project, publication record and channel
- daily channel snapshots
- daily per-video snapshots (batched)
- optional retention snapshots
- collection timestamp, period start/end, sync state, last success, errors and
  next retry time

Guarantees:

- deterministic snapshot ids prevent duplicate logical snapshots
- all writes use a temporary file + atomic replace
- missing metrics do not overwrite previously available values
- deleted videos do not delete their historical snapshots
- a sync interrupted by process exit is marked failed/retryable on next start
- old snapshots are not pruned by a sync; the API request depth is 731 days,
  enough for a 365-day window plus its previous equivalent period
- no credential or token is written to this file

### Dashboard

The Analytics page now contains:

- 7/28/90/365-day selectors and a custom date-range picker
- overview cards for views, watch time, likes, comments, published videos and
  lifetime public views
- comparison against the previous equivalent period
- explicit distinction between YouTube channel totals and NoClip-linked videos
- views trend drawn from persisted daily snapshots
- video list with thumbnail, title, publication date, project/topic/category,
  views, likes, comments, watch time, average view duration, engagement and
  growth
- sorting by most views, likes, comments, engagement, recent or growth
- project, research-topic, content-preset and publish-period comparisons
- deterministic insights with period, calculation, evidence ids and confidence
- sync status, last success, retry time, permission-required, error, loading and
  empty states
- on-demand audience-retention chart for the top video
- the previous local workspace counters retained below the creator dashboard

No placeholder videos, fake statistics, invented percentages or mock charts
were added.

### Synchronization

- Manual `Sync now`.
- Automatic background sync after startup when connected and stale.
- Runs through `JobsService.start_background` (parallel-safe network path), not
  the single heavy clipping/render slot.
- A process lock plus persisted `running` state prevents duplicate concurrent
  synchronization.
- Quota/rate-limit, network, auth and permission failures are classified.
- Temporary failures schedule a bounded retry/backoff; auth failures stop and
  request reconnect.
- Last successful sync, partial result, failed state and next retry are visible.
- No credentials are returned to Flutter or written to logs.

### Deterministic insights

Implemented without an LLM. Examples:

- most-viewed video in the selected period
- engagement above the view-weighted average
- videos losing at least half their previous-period views
- change in average view duration versus the previous period
- insufficient-data insight when fewer than two videos have views

Every insight carries the period, the calculation, and video/project evidence.
The copy explicitly avoids causal claims.

## Architecture and files changed

New:

- `engine/services/creator_analytics_service.py` — API collection, snapshots,
  aggregation, comparisons, insights, retention, sync scheduler/state.
- `engine/tests/test_creator_analytics.py` — 12 focused engine tests.
- `lib/models/analytics_models.dart` — typed tolerant analytics payloads.
- `test/analytics_creator_test.dart` — 4 dashboard/permission/parser tests.
- `docs/ANALYTICS_AUDIT.md` — mandatory pre-implementation audit.
- `docs/MILESTONE_E_FINAL_REPORT.md` — this report.

Modified:

- `engine/services/secrets_service.py` — analytics read scopes; fixed encrypted
  scope validation on load.
- `engine/services/youtube_service.py` — analytics endpoint override and
  `access_token_for_read()` without persisting access tokens.
- `engine/engine.py` — service wiring, scheduler lifecycle, RPC handlers and
  dispatcher routes.
- `lib/state/app_state.dart` — dashboard/status/sync/retention state and RPCs.
- `lib/ui/pages/analytics_page.dart` — creator dashboard plus preserved local
  workspace section.
- `engine/tests/test_youtube_service.py` — scope assertions.
- `docs/PHASES.md` — Milestone E record.

RPC methods added:

- `analytics.dashboard`
- `analytics.sync.start`
- `analytics.sync.status`
- `analytics.retention`

`analytics.get` now returns the existing local report under `analytics` plus
`creator_status`, preserving prior callers.

No second project registry, publication ledger, OAuth store, renderer or clip
pipeline was introduced. The heavy queue, single-heavy-job guard and project
fairness are untouched.

## API permissions and limitations

Scopes requested:

```
https://www.googleapis.com/auth/youtube.upload
https://www.googleapis.com/auth/youtube.readonly
https://www.googleapis.com/auth/yt-analytics.readonly
openid email profile
```

Documented limitations:

- **Revenue** is unavailable without the monetary analytics scope, which was
  deliberately not requested.
- **Audience retention** is fetched per video on demand, not during every sync.
- **Reporting lag:** YouTube Analytics can lag real time by roughly 1–3 days.
  Recent days may be absent; they remain gaps, not zeros.
- **History before first sync:** YouTube does not expose arbitrary per-day
  history for an app that has never collected it. NoClip builds history from
  successful syncs.
- **Metric drift:** Google can reject individual metric groups or metrics by
  dimension. NoClip preserves the returned data and marks the rejected metrics
  unsupported.
- **Private/deleted videos:** metadata may disappear; saved analytics remain.
- **Categories:** NoClip has no separate category field. Comparisons use the
  project's existing content preset and label that fact in the UI.
- **Time zone:** YouTube daily rows use the channel's reporting date; the UTC
  collection time is stored separately.

## Security findings

- The existing DPAPI blob stored the OAuth scope inside the encrypted
  `protected` map, but `SecretsService.load()` read it from the envelope root.
  That meant a direct token read could accept an old upload-only grant even
  though `status()` reported it stale. This was fixed to validate both locations
  and refuse a scope mismatch with `SECRET_SCOPE_MISMATCH`.
- Analytics JSON contains only public metadata and aggregate metrics. Tests
  confirm no access/refresh token field is written.
- `access_token_for_read()` refreshes into memory only and does not persist the
  short-lived access token.
- API payloads are parsed strictly; invalid numbers become unavailable.
- No unrestricted shell execution or browser automation was added.
- Credentials remain in the existing DPAPI vault. Logs and Flutter payloads do
  not contain tokens.

## Tests and exact results

Run on 2026-11-10 on the user's Windows machine:

| Check | Command | Result |
|---|---|---|
| Engine suite | `cd engine && python -m unittest discover -s tests -p "test_*.py"` | **784/784 passed** |
| Focused analytics | `cd engine && python -m pytest tests/test_creator_analytics.py -q` | **12/12 passed** |
| Flutter analyze | `flutter analyze` | **0 issues** |
| Flutter tests | `flutter test` | **160/160 passed** |
| Package isolation | `python tools/verify_package.py` | **38/38 passed** |
| Packaged GUI | `python tools/verify_packaged_gui.py` | **133/133 passed** |

The packaged GUI gate used the exact final executable and covered real media
import, transcription, clip discovery, rendering, QC, Video Review,
approval/rejection, Content Research with a live provider, Ranking Studio,
restart persistence, and complete deletion cleanup.

New analytics tests cover:

- official-shaped token/channel/video/analytics responses
- channel and per-video parsing
- metric availability when a group is rejected
- malformed/empty values stay unavailable
- deterministic/idempotent snapshots
- deletion marks a video unavailable without erasing history
- 7/28/90/365/custom period calculations and previous-period comparison
- channel aggregation versus linked-video/project aggregation
- quota/rate-limit classification and retry scheduling
- auth-required classification for an old upload-only scope
- duplicate concurrent sync rejection
- restart recovery of a running sync
- background dispatch does not use the heavy job start path
- retention available/unsupported handling

Flutter tests cover populated dashboard rendering, sorting, period data,
permission-required/empty states, already-running sync feedback, and conservative
parsing of absent metrics.

## Real YouTube verification status

**BLOCKED.**

Evidence:

- No YouTube OAuth client is configured in this workspace's packaged settings.
- No DPAPI grant is present under `LATEST_APPLICATION/workspace/secrets/`.
- No publication ledger records exist in `LATEST_APPLICATION/workspace/published/`.
- Consequently no real channel, video or analytics response could be retrieved.

This was not substituted with mocks presented as live. The local HTTP sandbox
uses the documented response shapes to verify parsing and failure handling, but
it is explicitly not claimed as real-account verification.

To complete the blocked step:

1. In NoClip Settings, add a Google **Desktop app** OAuth client id/secret.
2. Open Publishing and connect the channel again. The added read scopes require
   a fresh consent; an old upload-only grant will correctly report `stale`.
3. Publish at least one video through NoClip so the publication ledger has a
   linked video (or reconnect a channel whose ledger already has records).
4. Open Analytics → **Sync now**.
5. Confirm channel totals, video rows, trends and insights match the YouTube
   Studio/Analytics account for the same period.
6. Record that result before changing the status of success criterion 1.

## Packaged application

Final executable:

`C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION\NoClip.exe`

SHA256:

`2B1E86C69333AB73A4E06A381E335BE6A83BAA57A6CCD59A1EC2EE53688D91D7`

The packaged executable hash matches the fresh Flutter release build exactly.
The package uses its own `data_root`:

`C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION\workspace`

The prior known-good package folder remains at:

`C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION_PREVIOUS_20261110`

## Known issues / remaining blockers

1. **Real-account YouTube verification is blocked** as described above. This is
   the only unmet final success criterion.
2. Revenue is not supported because monetary scope was intentionally not
   requested.
3. Retention is available on demand for one video, not as a channel-wide table.
4. YouTube reporting lag can leave the newest 1–3 days absent.
5. Historical data starts at the first successful sync; it cannot be backfilled
   by this app where the API does not expose it at the requested granularity.
6. The populated creator dashboard was verified by widget tests against
   official-shaped data. It was not visually inspected in the packaged window
   with live YouTube data because no account was available.
