# NoClip — Milestone H Final Report

## Production hardening, real-world validation and packaged acceptance

Date: 2026-11-11

Status: **IMPLEMENTED AND VERIFIED LOCALLY — LIVE YOUTUBE PUBLICATION AND
REAL-ACCOUNT ANALYTICS BLOCKED**

Milestone H hardened the existing A–G platform without adding a second
renderer, research store, review authority, publication ledger, queue, project
registry or Flutter execution loop. The changes are concentrated in the review
surface, autonomy state transitions, publication-history retention, verification
tooling and documentation.

## Result summary

| Area | Result | Evidence |
|---|---|---|
| H1 source/package audit | **PASS** | `docs/MILESTONE_H_AUDIT.md`; G hash verified before changes |
| Representative visual review | **PASS** | five interior frames in `video_review_page.dart`; 3 sampling tests |
| Real-media framing | **PASS** | fresh `framing_modes_check.py`: **35/35**, two_person + single_person |
| Autonomy pause durability | **PASS** | pause-during-step regression test; user state cannot be overwritten |
| Archived publication history | **PASS** | deletion regression test; analytics reads `published/_archive` |
| Live Wikipedia research | **PASS** | live search + retrieval; 3 results; CC BY-SA 4.0 recorded |
| Live Exa research | **BLOCKED** | no API key stored; provider reports unavailable |
| Live YouTube upload/analytics | **BLOCKED** | no OAuth client/grant/channel; no mock presented as live |
| Full engine regression | **PASS** | **806/806** in 503.029s |
| Flutter analyze/tests | **PASS** | no issues; **176/176** tests |
| Package isolation | **PASS** | **38/38** checks on final `LATEST_APPLICATION` |
| Packaged GUI acceptance | **PASS** | **140/140** checks on the exact packaged executable |
| Previous known-good package | **PRESERVED** | `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_G` |

The only external blockers are a real Google OAuth grant/channel and an Exa API
key. They prevent live YouTube verification and live Exa verification; they do
not prevent local research through Wikipedia, local production, or the packaged
acceptance suite.

## What changed

### 1. Representative frames before approval

`lib/ui/pages/video_review_page.dart` now loads five real frames sampled across
the rendered duration through the existing `media.thumbnail` RPC. The strip is
shown above the transcript and approval controls, with timestamp labels. It
does not approve anything, create a second review authority or alter rendering.

- sampling avoids the first/last frames and returns no fake frames for an
  unknown duration;
- a failed extraction says so and asks the reviewer to play the render;
- `lib/models/models.dart` reads `output.duration_s`, falling back to the clip
  or QC duration, so joined editor renders also show the strip;
- `test/review_frames_test.dart` covers normal, short, invalid and infinite
  durations.

No crop, framing or safety threshold was weakened.

### 2. Pause/cancel precedence during autonomy

`engine/services/autonomous_service.py` now writes workflow progress through
`_update_from_automation`, which refuses to replace a user `PAUSED` or
`CANCELLED` state. The loop also checks the persisted plan before and after
`workflows.run_now`. A step that reports `RUNNING` as the user pauses can no
longer flip the plan back to `RUNNING`.

The regression test pauses the plan inside a fake in-flight step and asserts the
final state remains `PAUSED` with no second dispatch.

### 3. Publication history survives project deletion

Project deletion already archived the publication ledger under
`published/_archive/`, but creator analytics skipped every `_` directory.
`CreatorAnalyticsService._ledger_videos` now reads both live ledgers and archived
ledger files, preserving project/video association from the ledger document.

The regression test copies the ledger, deletes the live project folder, and
still finds both published video IDs. Publication history is retained; it is
not re-created or fabricated.

### 4. Verification and documentation corrected

- `docs/ARCHITECTURE.md` now describes local and YouTube analytics layers,
  the analytics scopes, stale-grant behavior and archived-ledger retention.
- `docs/YOUTUBE_VERIFICATION.md` documents `youtube.readonly` and
  `yt-analytics.readonly`, the reconnect requirement and real analytics checks.
- `docs/DEVELOPMENT.md` no longer carries 441/157/112-era counts.
- `docs/USER_GUIDE.md` explains the five-frame checkpoint.
- `docs/PHASES.md` records Milestone H and the scope history.
- `tools/benchmark.py` now reads the real `media.import`, `media.probe` and
  `renders.list` response shapes instead of printing `None`.

## Real-world verification

### Framing

Command:

```text
python tools/framing_modes_check.py --media two_person,single_person
```

Result: **PASS**, **35/35 checks**, fresh `report.json` (2026-11-11).

- two_person: Smart Auto and Fullscreen Crop rejected a crop that sliced an
  important face and recorded the reason; Preserve kept every source face; all
  delivered files had zero sliced faces and passed QC.
- single_person: Smart Auto and Fullscreen Crop kept the face with no black
  pillar; Preserve kept the whole picture; all delivered files had zero sliced
  faces and passed QC.
- the framing style changed rendered pixels rather than only project metadata.

This fresh H result is limited to those two source categories. Older
nine-category reports were not counted as current evidence.

### Research

Live command:

```text
python engine/research_live_check.py "climate change mitigation" --limit 3
```

Observed through the production network guard:

- provider: Wikipedia (MediaWiki API);
- 3 results;
- first result `Climate change mitigation`;
- retrieval timestamp `2026-11-11T08:23:43Z`;
- rights: CC BY-SA 4.0, attribution and share-alike required;
- article text retrieved and bounded.

Exa was not tested live because no key is stored. That is reported as
**BLOCKED**, not as success.

### Performance

Command: `python tools/benchmark.py`

Source: `two_person_20s.mp4` (20.053s, 640×360, 1.1 MB).

| Measurement | Observed |
|---|---|
| Engine cold start → ping | **1.47 s** |
| Idle engine RSS | **73 MB** |
| Import copy + probe + thumbnail | **0.23 s** |
| CPU transcription | **62.6 s** (3.12× realtime) |
| Discovery / clip planning | **1.0 s** (3 candidates) |
| One 1080×1920 render | **37.2 s** |
| Peak engine RSS | **575 MB** |
| Rendered output | 1080×1920, 19.467s, H.264/AAC |

The CUDA runtime probe fails because `cublas64_12.dll` cannot be loaded. No GPU
acceleration is claimed. The single-heavy-render guard remains in place.

## Acceptance

### Engine

```text
cd engine
python -m unittest discover -s tests -p "test_*.py"
Ran 806 tests in 503.029s
OK
```

### Flutter

```text
flutter analyze
No issues found!

flutter test
176/176 passed
```

### Package isolation

```text
python tools/verify_package.py
RESULT: 38 passed, 0 failed
```

The packaged engine used the bundled CPython 3.10, package-local FFmpeg and
FFprobe, package workspace and bundled speech/vision models. The developer
Python, PATH and model location were not used.

### Packaged GUI

```text
python tools/verify_packaged_gui.py
140/140 packaged GUI checks passed
```

The run launched `LATEST_APPLICATION\NoClip.exe`, completed the real local clip
workflow, visual review, live Wikipedia research, report generation, Ranking
Studio render/approval, restart persistence, project asset inspection and
project deletion. The packaged workspace returned to its pre-test state.

Two environment warnings were recorded for an unrelated foreground Microsoft
Edge window; they did not affect any check.

## Package and preservation

Previous Milestone G package:

```text
LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_G
10,251 files, 2.62 GB
NoClip.exe SHA256 0A9E739EFE6A1414276D72D0D18B8BBCE1FCB8DD6EE8EC957E16F2C6AD421B66
```

Final Milestone H package:

```text
LATEST_APPLICATION
10,236 files, 2.63 GB
NoClip.exe SHA256 B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B
```

The packaged executable hash matches the fresh Flutter release build from the
clean packaging run.

## Remaining blockers and limitations

1. **Live YouTube upload — BLOCKED.** No real OAuth client, grant or channel is
   configured. The PKCE/scopes/DPAPI/upload/ledger code paths were audited and
   tested locally, but no live video ID, processing state, thumbnail or Studio
   comparison exists.
2. **Real-account analytics — BLOCKED.** No connected channel or real snapshot.
   Quota/auth/retention behavior is tested with local API servers; it is not
   presented as live Google behavior.
3. **Live Exa — BLOCKED.** No API key is stored. Wikipedia is live-verified.
4. **GPU transcription — unavailable on this machine.** The CUDA device is
   visible but the cuBLAS 12 runtime is not loadable. Measured performance is
   CPU-only.
5. **Framing corpus scope.** The fresh H framing run covers two-person and
   single-person footage. The code's unit/geometry coverage and older
   nine-category harness remain, but those older results are not relabelled as
   fresh H evidence.
6. **Level 4 autonomy remains policy-bounded.** It does not grant unrestricted
   publishing, and canonical approval remains mandatory. Its retry capability
   is intentionally no broader than level 3 in this release.

## Files changed

- `lib/ui/pages/video_review_page.dart`
- `lib/models/models.dart`
- `test/review_frames_test.dart`
- `engine/services/autonomous_service.py`
- `engine/tests/test_autonomous_service.py`
- `engine/services/creator_analytics_service.py`
- `engine/tests/test_creator_analytics.py`
- `tools/benchmark.py`
- `docs/ARCHITECTURE.md`
- `docs/YOUTUBE_VERIFICATION.md`
- `docs/DEVELOPMENT.md`
- `docs/USER_GUIDE.md`
- `docs/PHASES.md`
- `docs/MILESTONE_H_AUDIT.md`
- `docs/MILESTONE_H_ROADMAP.md`
- `docs/MILESTONE_H_FINAL_REPORT.md`

## Final executable

`C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION\NoClip.exe`

SHA256:

```text
B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B
```

Milestone H is locally verified and packaged. Live YouTube publication,
real-account analytics and live Exa remain honestly blocked by missing external
credentials.
