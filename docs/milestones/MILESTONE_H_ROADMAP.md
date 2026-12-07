# NoClip — Milestone H Roadmap

Date: 2026-11-11

Status values: **DONE**, **IN PROGRESS**, **BLOCKED (external)**.

## H1 — Audit and reliability baseline

**Status: DONE**

Deliverables:

- `docs/MILESTONE_H_AUDIT.md`
- this roadmap
- verified G executable hash and evidence inventory

Exit criteria: implemented vs partial vs blocked is separated by source
evidence; no live claim is made without a live result.

## H2 — Video quality and review reliability

**Status: DONE**

Work:

1. Add a five-frame representative strip to the clip review surface, sampled
   across the render, using the existing thumbnail RPC. No new renderer or
   thumbnail service.
2. Keep the three framing modes and all crop fallback/safety rules unchanged.
3. Add a regression test for the frame-strip sampling logic.
4. Re-run the real-media framing mode check against this source revision and
   archive the fresh report.
5. Record representative-frame inspection in the user guide.

Exit criteria: a reviewer can see output across the whole clip before approval;
real-media framing checks pass with no safety fallback weakened; fresh report
exists and is cited in the final report.

## H3 — Research provider and evidence reliability

**Status: DONE (Wikipedia live; Exa BLOCKED)**

Work:

1. Run a live Wikipedia search and persist the observed result.
2. Verify attribution, retrieval date and provider-error behavior from tests.
3. Keep Exa visibly unavailable when no key exists; do not substitute fixtures.
4. Document the remaining live-provider blocker.

Exit criteria: at least one live reputable provider is verified from this
machine; unavailable providers are reported honestly; evidence remains persisted
and attributable.

## H4 — YouTube real-account verification

**Status: BLOCKED (external)**

Work completed without credentials:

1. Verify scope, PKCE, DPAPI storage, resumable upload, duplicate/ledger,
   scheduling and metadata code paths by source and tests.
2. Verify the analytics read path uses the stored OAuth grant and channel.
3. Document the exact secure setup steps and the PRIVATE-first verification run.

Exit criteria (not achievable here): a real OAuth client and channel grant; one
PRIVATE upload whose video ID, processing state, thumbnail, metadata and
analytics are checked against YouTube Studio; no public upload without explicit
authorization.

## H5 — Autonomous Creator safety and recovery

**Status: DONE**

Work:

1. Make a user pause durable against a concurrently finishing workflow step.
2. Keep cancellation higher priority than pause and pause higher than resume.
3. Add a regression test that reproduces pause-during-step.
4. Document that Level 4 adds no publishing authority and that approval remains
   mandatory.
5. Verify restart recovery and retry bounds through existing autonomy/queue
   tests.

Exit criteria: user pause and cancel cannot be overwritten by automation;
permission and approval boundaries remain enforced; recovery tests pass.

## H6 — Performance and resource measurement

**Status: DONE**

Work:

1. Run the existing benchmark harness on this machine.
2. Record startup, import/transcription/render timings and peak memory where the
   harness supports them.
3. Do not attribute GPU acceleration unless the benchmark proves it.
4. Preserve the single-heavy-render guard.

Exit criteria: measured values are recorded with command and source file; no
synthetic or remembered numbers.

## H7 — UI consistency and usability

**Status: DONE**

Work:

1. Add the visual checkpoint without introducing a second review authority.
2. Verify review status, frame labels and empty/error states are honest.
3. Run `flutter analyze` and Flutter tests.
4. Update user-facing docs for the new checkpoint and current scope.

Exit criteria: consistent navigation, visible approval state, useful failures,
and no placeholder shown as complete in the reviewed surfaces.

## H8 — Security, regression and packaged acceptance

**Status: DONE**

Work:

1. Preserve the G package under a new `LATEST_APPLICATION_PREVIOUS_*` path.
2. Rebuild cleanly, package, verify package isolation and run packaged GUI
   acceptance.
3. Run full engine and Flutter suites against the final source.
4. Compute the final SHA256 and write `docs/MILESTONE_H_FINAL_REPORT.md`.
5. List unresolved external blockers explicitly.

Exit criteria met: engine **806/806**, Flutter **176/176**, analyzer clean,
package isolation **38/38**, packaged GUI **140/140**; previous G package
preserved; final hash recorded; live YouTube and Exa remain labelled blocked.

## Ordering and stop rule

H2 and H5 are implemented first because they affect user trust and automation
safety. H3, H6 and H8 are evidence runs. H4 cannot be completed without external
credentials and will not be marked done. Work continues through every step that
does not require user credentials or publication authorization.
