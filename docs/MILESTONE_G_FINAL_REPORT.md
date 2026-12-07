# NoClip — Milestone G Final Report

## Autonomous Creator

Date: 2026-11-11

Status: **IMPLEMENTED AND VERIFIED LOCALLY — LIVE YOUTUBE PUBLISHING AND
REAL-ACCOUNT ANALYTICS BLOCKED**

Milestone G adds a controlled autonomy layer over NoClip's existing research,
ranking, production, rendering, QC, canonical review, publishing and analytics
services. It does not add a second renderer, approval authority, publication
ledger, asset registry or project registry, and it does not run a separate
Flutter-side execution loop.

## Result summary

| Area | Result | Evidence |
|---|---|---|
| Goals and preferences persist across restart | **PASS** | save/reopen engine test; atomic `autonomy/goals.json` |
| Autonomy level enforcement | **PASS** | level 1/2/3/4 policy tests; level 2 plan approval; level 3 bounded retry |
| Evidence-backed planning | **PASS** | persisted provider results and sources; per-component bases and confidence |
| Ranking Studio integration | **PASS** | two evidence-linked candidates, explicit scores/order, no invented evidence |
| Autonomous production through Workflow Automation | **PASS** | real local video, real Whisper, real render, QC and canonical review |
| Safe self-correction with hard limits | **PASS** | `RENDER_FAILED` → one retry → completed; correction record and retry count |
| Canonical approval enforcement | **PASS** | rendered output remained `pending` until canonical review; no self-approval |
| Publishing authorization | **PASS (policy) / BLOCKED (live)** | only `canonical` accepted; no OAuth account for a real upload |
| Analytics feedback | **PASS (honest unavailable state) / BLOCKED (real account)** | no zero/invented metrics; reduced-confidence planning |
| Restart recovery | **PASS** | persisted plans, workflow reconciliation, interrupted planning paused |
| Resource limits, cancellation, project isolation | **PASS** | daily/concurrency limits, cancel, project-scoped RPC tests |
| Security boundaries | **PASS** | credential-shaped keys rejected; no shell/LLM agent; canonical review only |
| Full engine regression | **PASS** | **804/804** tests |
| Flutter analyze/tests | **PASS** | no issues; **173/173** tests |
| Package contents | **PASS** | **38/38** checks on `LATEST_APPLICATION` |
| Packaged GUI acceptance | **PASS** | **140/140** checks from the exact packaged executable |
| Live YouTube publication/analytics | **BLOCKED** | no real OAuth client, grant, channel or account data |

## Architecture

```text
Creator Goals  <data_root>/autonomy/goals.json
      |
      v
AutonomousService  <data_root>/autonomy/plans.json + activity.json
  |-- opportunity scorer: goal relevance, evidence, feasibility, diversity,
  |   optional observed history
  |-- ResearchEngine / ResearchService (existing provider registry and jobs)
  |-- RankingService (existing candidates, scores, order, explanations)
  |-- WorkflowService (existing production/render/QC/review/publish stages)
  |-- ReviewService (the only canonical approval authority)
  |-- PublicationService (the only publication ledger)
  |-- CreatorAnalyticsService (read-only observed performance)
  `-- dashboard/read model and audited activity
      |
      v
Existing workflow engine and durable queue
```

The planner stores goals, plans, decisions, corrections and activity. Project,
research, ranking, workflow, review, publication and analytics records stay in
their existing stores. Plans reference those records by ID; they do not copy or
replace them.

### Persistence

- `<data_root>/autonomy/goals.json`
- `<data_root>/autonomy/plans.json`
- `<data_root>/autonomy/activity.json`

Writes are atomic. The shared workflow store additionally retries its atomic
`os.replace` on Windows sharing violations, so concurrent planner reads cannot
turn a completed workflow save into a lost workflow.

### Engine RPC surface

`autonomy.dashboard`, `autonomy.goals`, `autonomy.goals.save`,
`autonomy.plans`, `autonomy.plan.get`, `autonomy.plan.create`,
`autonomy.plan.run`, `autonomy.plan.approve`, `autonomy.plan.pause`,
`autonomy.plan.resume`, `autonomy.plan.cancel`, `autonomy.plan.review`,
`autonomy.activity`, `autonomy.learning`.

All mutating plan operations are engine-side and project-scoped. Flutter calls
these RPCs; it never executes research or production itself.

## Features

### Creator goals and preferences

Persisted fields cover niche, audience, language, formats, preferred duration,
publishing frequency, target platforms, tone, prioritized and avoided topics,
quality requirements, research requirements, available production resources,
autonomy level, publication opt-in and resource policy. Goals can be edited at
any time and are snapshotted into each plan so later decisions remain
explainable.

Goals are separated from performance. A target is a configuration; the
dashboard does not present it as an achieved result.

### Autonomy levels

| Level | Name | Behavior |
|---|---|---|
| 1 | Assisted | Recommends opportunities and prepares a plan; the user starts execution. |
| 2 | Supervised automation | Researches and prepares a ranking/workflow automatically, then waits for plan approval; rendered content still requires canonical approval. |
| 3 | Conditional autonomy | Researches, plans and starts production within configured limits; may retry allow-listed safe failures; always stops at content approval. |
| 4 | Extended autonomy | Same durable gates and retry policy under explicit limits; canonical content approval is still mandatory by default. |

Changing the level is an explicit user action. No planner decision can raise its
own level or grant itself new permissions.

### Autonomous planner and evidence

The planner uses persisted provider results and saved sources. Candidate scores
combine:

- goal relevance (0.35),
- evidence quality (0.30),
- production feasibility (0.20),
- content diversity (0.15),
- observed historical performance (0.15, only when real analytics exist).

Every component records its value, basis, whether it is observed and its
confidence. Candidates with no saved source are not eligible. Avoided topics
are excluded. Missing visual assets make a candidate infeasible rather than
silently substituting unrelated footage. When analytics is unavailable, the
history component is omitted and confidence is explicitly reduced.

The planner does not generate claims, source records or performance values. A
provider result is treated as provider data, not verified truth.

### Research

The planner reuses `ResearchEngine.start_search`, the configured provider
registry, network restrictions and durable job records. It creates a persisted
topic and search, waits for the search record, registers returned URLs as
sources with deduplication, and enforces the configured minimum source count.
It can reuse a completed search when a plan is resumed.

No unrestricted browser, shell tool or LLM agent is introduced.

### Content selection and ranking

Candidates are added through `RankingService.add_candidate`, with source IDs,
evidence IDs, discovery query, URL and planner explanation. Scores are written
through the existing criterion API and the order through `set_order`. The
resulting ranking is the same artifact used by Ranking Studio and the existing
workflow template. Selection and rejection reasons are persisted.

### Autonomous production

The plan prepares a ranking and creates the existing `tpl-existing-ranking`
workflow with fixed configuration:

- research stage disabled (because the prepared ranking already has evidence),
- ranking discovery and order suggestion disabled,
- existing script and production-plan generation enabled,
- existing render/narration/captions pipeline enabled when resources allow,
- QC required,
- canonical review required,
- publish disabled unless the user explicitly enabled publishing after
  approval and targeted YouTube,
- analytics association enabled, not required.

The workflow engine, queue, heavy-job guard and recovery behavior are unchanged.

### Self-correction

A failed workflow is retried only when all of these hold:

- the failure code is allow-listed,
- the workflow says the failure is retry-safe,
- the plan is at level 3 or 4,
- safe retry is enabled in policy,
- the retry count is below the configured maximum.

Each attempt records the original error, proposed correction, retry number and
artifact-preservation statement. The result and final validation come from the
re-run workflow. Retries do not approve content. A rejected or revision-needed
canonical review leaves the previous render and review record in place and marks
the plan failed with `artifacts_preserved: true`; it does not overwrite an
approved artifact.

### Approval and publishing

The gate remains:

```text
Production -> QC -> canonical Review & Approval -> user approval -> publishing
```

`autonomy.plan.review` calls `ReviewService.decide(..., source="autonomous")`.
The planner cannot write a review decision directly. The only accepted
publishing authorization is `canonical`; `preauthorized` and similar values are
rejected. Default `publish_after_approval` is false.

A missing OAuth connection remains an authentication-required state. No
publication is claimed without a verified result from the existing publication
orchestrator.

### Performance learning

The learning view reads real persisted analytics snapshots through
`CreatorAnalyticsService`. It distinguishes observed topic totals, calculated
planner scores, deterministic interpretations and recommendations. Historical
association is never presented as a guarantee of future performance.

When analytics is disconnected, the result is `available: false` with a reason;
no views, retention or other metric is fabricated. Planning still continues
with the historical component omitted.

### Dashboard

The Autonomous Creator page contains:

- creator profile and editable goals,
- autonomy level and publication policy,
- opportunity center with scores, evidence and explanations,
- execution monitor with active/completed stages, errors and controls,
- approval center backed by canonical review state,
- learning center with real analytics or an explicit unavailable state,
- persisted activity history,
- resource-limit and retry controls.

Progress is the workflow's completed-stage count. The page does not simulate
activity.

## End-to-end evidence

`engine/tests/test_autonomous_service.py::AutonomyEndToEndTests` used a real
temporary data root, a real project, `test_assets/golden_test_video.mp4`, a real
Whisper `tiny` transcription job and the real local render/QC/review pipeline.

External research was supplied by a controlled test provider (two persisted
URLs titled “First idea research” and “Second idea research”). This proves the
autonomy and evidence plumbing, but it is **not** a live internet research
verification.

Observed sequence:

1. Creator Goals saved at level 3 with a 15-second custom format, two required
   sources and `publish_after_approval=false`.
2. The planner created a persisted research topic and search, then registered
   both returned URLs as sources.
3. Two opportunities were scored from those saved sources. The first
   “First idea research” candidate won the documented weighted heuristic; both
   candidates remained linked to their source records. The ranking contained
   two candidates in an explicit order.
4. The planner created a prepared-ranking workflow and started it without
   manual stage clicks.
5. The real workflow produced script/production artifacts, rendered a local
   output file, and ran QC successfully.
6. The workflow stopped at `WAITING_FOR_APPROVAL`. The canonical review record
   for the render was `pending`; no autonomous approval had occurred.
7. `autonomy.plan.review(..., "approved")` created a canonical approval. The
   workflow then completed. The analytics stage was `SKIPPED` and recorded the
   workflow ID because no analytics account is connected.
8. The plan reached `COMPLETED`, with the approved review and rendered artifact
   preserved.

This is a genuine local production run. It is not a claim of live research or
live YouTube publication.

## Failure recovery evidence

- The targeted E2E initially exposed a Windows `PermissionError` when the
  planner read `workflows.json` while the workflow writer replaced it. Reads
  now retry transient sharing violations and the atomic write retries
  `os.replace`; the E2E then passed in 180.599 seconds.
- `test_safe_retry_is_bounded_and_audited` drives a retry-safe `RENDER_FAILED`
  result through one allowed retry and a subsequent completion. It asserts the
  exact call sequence, retry count and recorded original error. The retry path
  is a controlled service-boundary fixture; no real renderer was corrupted to
  force a failure.
- Restart recovery pauses an interrupted research/planning record with
  `AUTONOMY_INTERRUPTED` and reconciles plans that already have workflows.
- Daily research, daily production and concurrency limits are enforced before
  automatic work. Cancellation persists and cannot be resumed into a completed
  state.
- A missing workflow becomes an explicit `WORKFLOW_LOST` failure; it is not
  replaced with a fabricated progress state.

## Security results

- Recursive credential-key validation rejects tokens, passwords, API keys and
  credential-shaped fields in goal input.
- Plans and activity contain no OAuth token or provider credential.
- Publishing authorization accepts only `canonical`; alternative
  preauthorization is rejected.
- The autonomous layer calls existing controlled services only. It adds no
  shell, arbitrary filesystem, unrestricted browser or LLM tool execution.
- Research uses the existing provider registry and network restrictions.
- Review decisions go through `ReviewService`; publication goes through the
  existing orchestrator and ledger.
- Plans and RPC results are project-scoped; another project's plans are not
  listed or operable through the project-scoped calls.
- Resource limits are persisted policy, not UI-only hints.

## Regression and packaging results

### Engine

From `engine/`:

```text
python -m unittest discover -s tests -p "test_*.py"
Ran 804 tests in 520.179s
OK
```

This includes the seven new autonomy tests and the real autonomous E2E.

### Flutter

```text
flutter analyze
No issues found! (ran in 33.1s)

flutter test
173/173 passed
```

The six autonomy page/model tests cover goal editing, the publish opt-in,
dashboard sections and plan controls.

### Package

```text
powershell -ExecutionPolicy Bypass -File tools/package.ps1 -Clean -Destination LATEST_APPLICATION
exit 0
```

- `tools/verify_package.py`: **38/38 passed, 0 failed**.
- `tools/verify_packaged_gui.py`: **140/140 passed**, including the four new
  Autonomous Creator checks (page opens, Creator profile, Opportunity center,
  Approval center).
- Packaged workspace starts clean and is restored to its pre-test state.
- The previous Milestone F package is preserved at
  `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_F` (2.62 GB, 10,225 files),
  SHA256 `8386C78B472C690A41968254C5870857829274F81254DF8C2BEE85635B6D24CB`.

## Files changed

New:

- `docs/AUTONOMOUS_CREATOR_AUDIT.md`
- `engine/services/autonomous_service.py`
- `engine/tests/test_autonomous_service.py`
- `lib/models/autonomy_models.dart`
- `lib/ui/pages/autonomy_page.dart`
- `test/autonomy_page_test.dart`
- `docs/MILESTONE_G_FINAL_REPORT.md`

Modified:

- `engine/engine.py` — service wiring, RPC methods and routes.
- `engine/services/workflow_service.py` — transient Windows read/replace retry
  for the shared workflow store.
- `lib/state/app_state.dart` — autonomy RPCs and dashboard state.
- `lib/ui/shell.dart` — Autonomous Creator navigation and page.
- `tools/verify_packaged_gui.py` — four packaged autonomy acceptance checks.
- `docs/PHASES.md` — Milestone G status and evidence.

## Known limitations

- Live internet research was not exercised in the E2E; the controlled provider
  fixture proves persistence, source linkage and selection, not a live search
  provider. A configured provider is still required for real discovery.
- Safe self-correction was verified with a controlled retry-safe failure at the
  service boundary, not by injecting a fault into the real renderer.
- Analytics learning currently uses deterministic analysis of persisted
  snapshots. No machine-learning model is trained, and none is claimed.
- The packaged GUI acceptance opens and inspects the four Autonomous Creator
  surfaces. It does not perform a full interactive rendered-content approval
  through every dashboard control.
- No live YouTube upload or real-account analytics is claimed.

## Remaining blockers

- **Live YouTube publishing: BLOCKED.** The workspace has no real OAuth client,
  user grant, channel or account. The application correctly reports the
  connection requirement; it does not synthesize a publication result.
- **Real-account analytics: BLOCKED.** Without a connected channel, observed
  performance and the historical-performance score component are unavailable.
  Planning reports reduced confidence rather than inventing values.
- A live external research provider remains environment-dependent; no live
  research result is claimed by this report.

## Final executable

`C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION\NoClip.exe`

SHA256:

```text
0A9E739EFE6A1414276D72D0D18B8BBCE1FCB8DD6EE8EC957E16F2C6AD421B66
```

The packaged executable hash matches the fresh Flutter release build produced
by the clean packaging run.
