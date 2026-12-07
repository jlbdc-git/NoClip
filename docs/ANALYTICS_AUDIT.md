# Milestone E — Creator Analytics Audit

Date: 2026-11-10

This audit is based on the actual source read before implementation. It covers the
existing publishing/OAuth path, secret vault, publication ledger, project/asset
registries, Analytics page, job infrastructure, tests and documentation.

## 1. Existing functionality that can be reused

### OAuth and YouTube access

- `engine/services/youtube_service.py` already owns the installed-app OAuth flow:
  loopback redirect on `127.0.0.1`, PKCE S256, state verification, token exchange,
  refresh-token storage, channel lookup, upload and processing polls.
- Endpoint overrides already exist for deterministic tests:
  `NCLIP_TEST_YT_TOKEN_URL`, `NCLIP_TEST_YT_UPLOAD_URL`,
  `NCLIP_TEST_YT_VIDEO_URL`, `NCLIP_TEST_YT_USERINFO_URL`,
  `NCLIP_TEST_YT_CHANNEL_URL`, `NCLIP_TEST_YT_THUMB_URL`.
- `YoutubeService._refresh_access_token()` already refreshes the long-lived grant
  and never persists the short-lived access token. It must be exposed internally
  to analytics as an in-memory access token, not copied into analytics files.
- `engine/engine.py` has one engine-owned `YoutubeService`; analytics must reuse it
  rather than construct a second OAuth authority.

### Credential vault

- `engine/services/secrets_service.py` stores the grant in
  `<data_root>/secrets/yt_oauth.blob` with Windows DPAPI (CurrentUser) and writes
  safe metadata to `yt_oauth.json`.
- The OAuth scope is inside the encrypted envelope. A scope change makes the old
  grant `stale`, which correctly forces a reconnect.
- Current scope is upload + identity only:
  `youtube.upload openid email profile`.

### Publication ledger

- `engine/services/publication_service.py` stores one guarded state machine per
  project at `<data_root>/published/<project_id>/publications.json`.
- Records carry `render_id`, `video_id`, `channel_id`, `channel_title`, `title`,
  `state`, `published_at`, `url`, metadata, errors and timestamps.
- Video ids are only recorded after YouTube confirms them. `PUBLISHED` records are
  terminal and cannot be duplicated.
- The ledger is the authoritative mapping from a YouTube video back to a NoClip
  project/render. It must not be copied or replaced by analytics.

### Projects and assets

- `ProjectsService` owns `<data_root>/projects/projects.json` and per-project
  documents. Projects contain title, notes, source media, render/review history
  and research relationships.
- `AssetsService` is the canonical asset registry and already records rendered
  outputs with `origin=ranking` or the clipping pipeline.
- Analytics must reference existing project ids and publication ids, not create a
  competing project authority.

### Analytics page and engine RPC

- `lib/ui/pages/analytics_page.dart` currently renders local workspace counters
  (projects, transcripts, renders, queue throughput, storage) from
  `analytics.get`.
- `engine/services/analytics_service.py` derives those local counters from
  projects, campaigns, queue and storage at read time and writes a cached
  `analytics/summary.json`.
- `AppState.refreshAnalytics()` calls `analytics.get`.
- The existing `h_analytics_get` returns the local report directly, while the
  Flutter model expects an `analytics` envelope. This mismatch is a pre-existing
  defect and must be corrected while keeping the local report available.

### Jobs, queue and background work

- `JobsService` has a single heavy executor plus a two-worker I/O executor used by
  network-bound research jobs (`start_background`, `parallel_safe=True`).
- `QueueService` is a durable SQLite queue with one heavy worker, project
  fairness, retry and restart recovery. Its job types all perform model/FFmpeg
  work and are intentionally serialized behind the heavy guard.
- Analytics synchronization is network-only. Putting it in the heavy queue would
  delay or be delayed by clipping/rendering, violating the milestone requirement.
  Therefore analytics sync uses the existing background job facility and a
  durable analytics sync-state record, with startup recovery. It shares the same
  `Job` protocol/events and never occupies the heavy slot.

## 2. Existing data structures

- `projects/projects.json`: project summaries; detail documents include research
  and render history.
- `published/<project_id>/publications.json`: publication state machine records.
- `secrets/yt_oauth.blob`: DPAPI encrypted OAuth client + refresh token +
  cached channel identity.
- `queue/queue.db`: durable heavy job queue.
- `analytics/summary.json`: local workspace snapshot (derived, not authoritative).
- Reviews are canonical under the existing review store; analytics never writes
  review decisions.

Analytics will add one local store:
`<data_root>/analytics/youtube/analytics.json`, containing channel identity,
video/project/publication links, immutable metric snapshots and sync state.
It is a reporting store, not a project/publication authority.

## 3. Required API capabilities and permissions

### OAuth scopes

The smallest practical read set for this milestone:

- `https://www.googleapis.com/auth/youtube.upload` — preserves existing upload.
- `https://www.googleapis.com/auth/youtube.readonly` — read channel/video
  metadata and status for videos in the publication ledger.
- `https://www.googleapis.com/auth/yt-analytics.readonly` — read channel and
  video Analytics reports.
- `openid email profile` — existing identity display.

This does **not** add monetary scope. `estimatedRevenue` is therefore requested
only where the account is actually entitled; otherwise it is recorded as
`unsupported`/`unavailable`, never zero.

Changing the scope invalidates existing upload-only grants. The UI must clearly
ask the user to reconnect once; the reconnect keeps upload permission.

### YouTube Data API v3

- `GET /youtube/v3/channels?part=snippet,statistics&mine=true` — channel identity,
  thumbnail and lifetime public counters.
- `GET /youtube/v3/videos?part=snippet,status,statistics&id=<ids>` — title,
  thumbnail, published date, privacy/upload status and public counters for
  ledger videos, including private/deleted/restricted detection.

### YouTube Analytics API v2

- `GET https://youtubeanalytics.googleapis.com/v2/reports`
- Channel daily report: `ids=channel==MINE`, `dimensions=day`,
  `metrics=views,likes,comments,shares,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,subscribersLost`
- Video range report: `dimensions=video`,
  `filters=video==<id1>,<id2>,...` (bounded batches), same core metrics.
- Audience retention (when requested/supported):
  `dimensions=elapsedVideoTimeRatio`,
  `metrics=audienceWatchRatio,relativeRetentionPerformance`,
  `filters=video==<single id>`.
- `estimatedRevenue` is requested only if the grant includes monetary access and
  the API accepts it; otherwise the metric remains unavailable.

API limitation: exact metric availability depends on report type, video
visibility, channel size, monetisation status and Google's rollout. A missing
metric must stay missing.

## 4. Missing functionality

- No analytics OAuth scopes; existing grants cannot read analytics.
- No Analytics API client, response parser or quota/error classification.
- No channel/video snapshot persistence, deduplication or historical periods.
- No mapping aggregation from the publication ledger into a channel view.
- No dashboard charts, video table, project comparison, period filters.
- No deterministic insight layer.
- No background synchronization with retry/backoff/status.
- Analytics page is local workspace counters, not creator performance.
- No tests for analytics permissions, parsing, persistence or UI.
- Existing `analytics.get` response envelope mismatch in Flutter.

## 5. Proposed implementation

### Engine

1. Extend OAuth scope in `SecretsService` and expose an internal access-token
   helper on `YoutubeService` that refreshes without persisting access tokens.
2. Add `CreatorAnalyticsService`:
   - reads publication ledgers to discover channel videos and project links;
   - fetches channel/video metadata through Data API;
   - fetches daily channel and per-video range reports through Analytics API;
   - requests metrics in compatible groups, classifying unsupported metrics;
   - normalizes rows by header name, validates types and dates;
   - writes immutable/upserted snapshots atomically and idempotently.
3. Snapshot identity is deterministic:
   `sha256(scope|channel|kind|video|start|end)`; syncing the same logical period
   updates that snapshot's available values and collection metadata instead of
   creating duplicates. Missing values never overwrite prior values.
4. Preserve video metadata and snapshots when a video disappears; mark status
   `unavailable`/`private`/`deleted` with the observed time.
5. Add `analytics.dashboard`, `analytics.sync.start`, `analytics.sync.status`,
   and `analytics.insights` RPCs, plus a corrected `analytics.get` envelope that
   still contains the local workspace report.
6. Background sync uses `JobsService.start_background` with one active sync per
   channel, persisted sync state, exponential retry and restart recovery. It
   never takes the heavy or queue worker slot.

### Flutter

Replace the local-only Analytics body with a creator dashboard:
- overview cards with period comparison;
- explicit data-source labels (YouTube channel total vs NoClip-linked videos);
- period selector 7/28/90/365 days and custom range when valid;
- video performance table with sorting;
- historical trend chart drawn from persisted snapshots;
- project/category/topic comparison;
- insights with period, calculation and evidence references;
- sync status, last success, partial/error states and permission-required state;
- empty/loading/error states with no fabricated values.

### Security and retention

- Access/refresh tokens never enter analytics JSON or UI logs.
- Analytics store contains public video/channel metadata and aggregate metrics
  only.
- All API payloads validated and bounded before persistence.
- No free-form shell/browser automation is added.
- Analytics deletion follows the app's existing data retention/clear controls;
  no remote data is deleted.

## 6. Risks and compatibility considerations

- **Scope change forces reconnect.** Existing upload grants become `stale`. This
  is intentional and must be communicated; upload capability is retained.
- **Metric drift/availability.** Google may reject a metric group or individual
  metrics. Requests must degrade gracefully and keep missing values unavailable.
- **Quota.** Analytics queries and Data API metadata cost quota. Sync must batch
  video ids and respect backoff/API errors.
- **Private/deleted videos.** Data API may return no item or restricted metadata;
  ledger history must remain, with the video marked unavailable.
- **Revenue scope.** Without monetary scope, revenue is unavailable. It must not
  be fabricated or treated as zero.
- **Time zones.** YouTube reports use channel-local reporting dates. Snapshots
  store the API date and UTC collection time separately.
- **Reporting lag.** YouTube Analytics can lag real time by roughly 1–3 days;
  the newest days may legitimately return no rows and must remain gaps, not
  zeros. The dashboard shows the observed-day count rather than interpolating.
- **Retention scope.** Audience retention is fetched per video, so the UI
  requests it on demand for one selected video instead of issuing one report
  per published video during every sync.
- **History depth.** The sync asks for at most 731 days, enough for 365-day
  windows plus their previous equivalent period. Older persisted snapshots are
  never deleted by a sync.
- **Existing queue fairness.** Analytics must not enter the heavy queue; the
  background I/O path plus persisted sync state preserves clipping/rendering.
- **Charting dependency.** Avoid adding a heavy chart package; draw simple real
  charts with Flutter custom painters/layouts.
- **Package isolation.** New paths must resolve through `settings.data_root`; the
  existing packager already rewrites `data_root` per destination.
- **Tests.** Existing 772 engine tests and 156 Flutter tests must keep passing.
