# NoClip — Milestone H.1 Product Audit

Date: 2026-11-11 (H.1 follow-up implementation)
Scope: product coherence, beginner journey, failure states, navigation and
release boundaries. This audit is based on the current source, the current
tests, the packaged Milestone H artifact and the H.1 acceptance evidence.

## 1. Executive assessment

NoClip's core promise is coherent: **one video in, finished vertical clips out,
then a human review and an optional publish.** The core journey is:

> **Projects & Videos → Create Clips → Review & Edit → Publish**

The package is technically strong on this machine: the engine, renderer, QC,
review authority, queue and package isolation are backed by real tests. The
product is **not cleared for external beta** because two P0 conditions remain:

1. **FFmpeg redistribution is not compliant.** The bundle is
   `ffmpeg 9.0.2-full_build-www.gyan.dev` with `--enable-gpl
   --enable-version3`, and the package has no consolidated FFmpeg licence,
   source offer or third-party notices.
2. **No independent clean-machine run exists.** Every packaged check ran on
   this developer machine. Package isolation is strong, but a fresh Windows VM
   with no Python, Flutter or FFmpeg on PATH has never completed the journey.

The beginner-facing drift identified in the original H.1 audit has been
addressed in source and the package has been rebuilt: navigation is eight
sections, the Dashboard has a first-run **Start here** card, optional tools are
visibly separated, and the Settings privacy copy is now accurate.

## 2. Evidence inspected

- `lib/ui/shell.dart` — 7 primary sections + Advanced & Experimental.
- `lib/ui/pages/dashboard_page.dart` — Start here card and navigation.
- `lib/ui/pages/settings_page.dart` — corrected local-first/network statement.
- `test/widget_test.dart` — 176 passing Flutter tests, including the navigation
  boundary and first-run card.
- `.e2e/h1_flutter_test4.log` — `All tests passed!` (176/176).
- `.e2e/h1_analyze.log` — `No issues found!`.
- `engine/tests/` — engine suite rerun for this phase (exact result recorded in
  the final report and release checklist).
- `LATEST_APPLICATION/NoClip.exe` — rebuilt package; hash in the final report.
- `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H` — preserved prior
  package at `B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B`.
- `tools/verify_package.py`, `tools/verify_packaged_gui.py` — package and GUI
  acceptance gates.

### Evidence caveat — screenshots

The earlier H.1 screenshots that showed Microsoft Edge were invalid as visual
evidence. The harness was tightened to activate NoClip and check the foreground PID.
The first follow-up run still saved a YouTube window; a topmost-window fix then
produced a real NoClip capture, but a later capture was 160×28 and no complete
run followed. The screenshot gate remains FAIL until a clean set is produced;
the bridge assertions remain valid independently.

## 3. Navigation and screen organization

The shipped rail has **seven primary sections plus one Advanced & Experimental
area**:

| Section | Pages (tabs) | User purpose |
|---|---|---|
| Dashboard | Overview | Start here, production counts, resources and failures |
| Projects & Videos | Projects, Media Library | Create a project, import/probe video, find imports |
| Create Clips | Clip Workflow, Batch, Clip Finder | One-click production, durable queue, discovery detail |
| Review & Edit | Video Review, Project Review, Editor | Inspect frames, compliance, edit, approve/reject |
| Publish | YouTube, Campaigns | Human-approved upload, metadata, compliance profiles |
| Analytics | Analytics | Local workspace metrics; optional channel data |
| Settings | Preferences, Diagnostics | Paths, defaults, engine checks |
| **Advanced & Experimental** | Research, Ranking Studio, Workflows, Autonomous Creator | Optional tools, never required by the core journey |

The Advanced boundary is a visible banner, not a permission change:

> “Advanced & experimental: optional tools that are not needed to import,
> process, review or publish a clip.”

No optional feature was deleted. Research, Ranking Studio, Workflows and
Autonomous Creator still open their real pages and keep their existing stores.
No shared networking, queue, storage or rendering infrastructure was removed.
Autonomy still stops at the canonical review approval gate, and publishing
still requires explicit human approval.

## 4. Primary user journey — actual behaviour

| Step | What the user does | What actually happens | Status / friction |
|---|---|---|---|
| 1. Launch | Open `NoClip.exe` | Flutter window, bundled engine handshake, status chip | Verified packaged on this machine |
| 2. First run | Read **Start here** on Dashboard | Three steps and **Choose a video**; Diagnostics shortcut | Implemented; widget-tested |
| 3. Import | Choose a video on Clip Workflow | `media.probe` shows duration/resolution/audio; Start enables | Verified packaged |
| 4. Configure | Choose clips, scorer, framing, content, captions, audio | Still several choices before the big button | Beginner friction remains |
| 5. Start | Press **START AI PROCESSING** | Existing queue pipeline: import → transcribe → discover → select → render → QC | Verified packaged |
| 6. Process | Watch progress | Real percentage only when measured; Cancel works | Verified packaged |
| 7. Review | Review & Edit → Video Review | Real frames, playback, QC/compliance, named approval | Verified packaged |
| 8. Publish | Publish → YouTube | OAuth/upload path exists; disconnected state is honest | Live Google test BLOCKED |
| 9. Reopen | Relaunch | Projects, renders, decisions and history survive | Verified packaged |

## 5. Implemented simplification decisions

1. **Seven primary destinations, one advanced area.** The rail now prioritises
   Projects/Videos, Create Clips, Review & Edit, Publish, Analytics and Settings.
   Research, Ranking Studio, Workflows and Autonomous Creator are grouped under
   Advanced & Experimental.
2. **First-run Start here card.** It appears when there are no projects or
   publications, explains three plain steps, links to Diagnostics and opens
   Clip Workflow. It is guidance, not a second workflow or a new wizard.
3. **Settings copy corrected.** The old “Phase 1 / later phases” sentence is
   gone. The page now says media and transcripts are processed locally, network
   use is limited to explicit model downloads, research the user starts, and
   YouTube publishing/analytics after connecting an account.
4. **No capability removed.** Advanced surfaces were separated first; shared
   services and user data were preserved.
5. **Packaged GUI harness tightened.** It now rejects foreign-foreground
   captures and is being retested with a topmost-window capture. The first
   follow-up run was not valid visual evidence and is recorded as such.

## 6. Remaining UX findings

Severity: **P0** release blocker, **P1** before external beta, **P2**
improvement.

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | P0 | GPL FFmpeg with no notices/source offer | **OPEN** — release blocker |
| 2 | P0 | No independent clean-machine acceptance | **OPEN / BLOCKED** — no VM |
| 3 | P1 | Whisper model revisions/checksums not pinned | **OPEN** |
| 4 | P1 | No whole-workspace backup/export guidance; delete is permanent | **OPEN** |
| 5 | P1 | No first-run guide beyond the Dashboard card | **PARTIAL** — card implemented, guide not shipped |
| 6 | P2 | Several processing choices before the first render | Open |
| 7 | P2 | Naming still varies between Clip Workflow, AI Auto Clipper and AI processing | Partially reduced |
| 8 | P2 | Duplicate “New project” affordances | Open |
| 9 | P2 | Video Review rows are hard to tell apart | Open |
| 10 | P2 | Version metadata: product 0.1.0 vs Windows resource fallback 1.0.0 | Open |
| 11 | P2 | No installer/uninstaller/updater | Open |
| 12 | P2 | Disk-space preflight absent | Open |

The original findings about eleven/nine navigation sections, Settings Phase 1
copy and advanced surfaces at the top level are **corrected in this build**.
They are not presented as remaining work.

## 7. Proposed larger changes — not implemented

These still need a product or packaging decision:

1. FFmpeg licence strategy: notices + GPL source offer, or an LGPL build.
2. Fresh-Windows-VM acceptance with no developer tools on PATH.
3. A short first-run guide (the card is implemented; a durable guide is not).
4. Workspace backup/export and a clearer recoverable deletion story.
5. Whisper revision/checksum pinning or bundling every supported variant.
6. Installer/updater and aligned version metadata.
7. Stable human-readable clip identity and grouping in Video Review.

## 8. Release assessment

| Question | Answer |
|---|---|
| Is the core product real? | **Yes** — packaged end-to-end on this machine |
| Is the beginner path clearer? | **Yes** — 7+1 navigation and a Start here card |
| Are advanced tools separated without deletion? | **Yes** |
| Is every check clean? | **No** — Flutter/package pass; engine has one teardown error and GUI is incomplete |
| Is it legal to redistribute as-is? | **Not established** |
| Is independent-machine proof present? | **No** |
| Release decision | **NOT READY** |

The decision is based on the release gates, not on the amount of cleanup
completed. The fastest path to controlled beta is licensing/notices and a clean
VM run; neither requires an architecture change or removal of features.
