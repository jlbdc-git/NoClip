# NoClip Documentation Index

## Navigation

| Audience | Documents |
|---|---|
| **New Users** | User Guide, Installation, Quick Start, Troubleshooting |
| **Existing Users** | Backups, Project Export/Import, Known Limitations |
| **Developers** | Development Setup, Architecture, Testing, Version Control |
| **Contributors** | Git Workflow, Code Conventions, Release Process |
| **Technical Architecture** | Architecture Document, Engine Protocol, Data Layout |
| **Testing and QA** | Test Commands, Acceptance Evidence, Known Defects |
| **Release and Version History** | Milestone Reports, Release Checklist, Version History |
| **Security and Licensing** | Security Model, Third-Party Notices, Model Licenses |
| **Historical Milestones** | H.1 — H.6 Final Reports |

---

## docs/user/

- [User Guide](USER_GUIDE.md) — Step-by-step usage from first launch to publishing
- [Installation Prerequisites](PHASES.md#phase-1---foundation-) — Flutter, Python, FFmpeg, packages
- [Known Limitations](MILESTONE_H6_PERSONAL_USE_READINESS.md#8-remaining-technical-limitations) — Blocked features and caveats
- [Troubleshooting](USER_GUIDE.md#17-troubleshooting) — Common symptoms and fixes
- [Backup Your Work](USER_GUIDE.md#16-back-up-your-work) — Project and workspace backup procedures

---

## docs/development/

- [Development Guide](DEVELOPMENT.md) — Setup, building, testing, and workflow
- [Git & GitHub Version Control](GITHUB_VERSION_CONTROL_SETUP.md) — Repository setup and push
- [Git Workflow](#git-workflow) — Branch management and commit conventions
- [Testing Commands](DEVELOPMENT.md#testing) — Engine and Flutter test commands
- [Build Instructions](DEVELOPMENT.md#building) — Flutter build steps

---

## docs/architecture/

- [Architecture Overview](ARCHITECTURE.md) — System design, key decisions, data layout
- [Engine Protocol](ENGINE_PROTOCOL.md) — RPC interface, method list, versioning
- [Project Foundation](MILESTONE_H_ROADMAP.md#project-foundation-milestone-a2-2026-11-05) — Three project stores

---

## docs/features/

- [Feature Matrix](CREATOR_PLATFORM_AUDIT.md) — Capability matrix, dependency map, milestones
- [Clip Workflow](USER_GUIDE.md#5-transcribe) — Transcription and clip discovery
- [Editor & Review](USER_GUIDE.md#8-edit-a-clip-through-9-review) — Non-destructive editing and human checkpoint
- [Campaigns & Compliance](USER_GUIDE.md#10-campaigns-compliance-the-last-gate) — Publishing gate and authorization
- [YouTube Publishing](USER_GUIDE.md#11-publish-to-youtube) — OAuth flow, metadata, upload
- [Batch Processing](USER_GUIDE.md#13-batch-processing) — Persistent queue and measured throughput
- [Ranking Studio](USER_GUIDE.md#14-ranking-studio-advanced-experimental) — Evidence-backed ranking videos

---

## docs/releases/

- [Release Notes](MILESTONE_H6_PERSONAL_USE_READINESS.md) — H.6 personal-use readiness
- [H.5 Final Release Audit](MILESTONE_H5_FINAL_RELEASE_AUDIT.md) — Real-world testing and brand identity
- [H.4 Release Readiness](MILESTONE_H4_RELEASE_READINESS.md) — FFmpeg LGPL build, project backup
- [Version History](#version-history) — Complete milestone version table

---

## docs/milestones/

- [H.6 — Branding Refinement & Personal-Use Readiness](MILESTONE_H6_PERSONAL_USE_READINESS.md) — Latest candidate, 141/141 GUI pass
- [H.5 — Final Release Audit](MILESTONE_H5_FINAL_RELEASE_AUDIT.md) — H.5 RC1, real-media matrix, transcript quality
- [H.4 — Release Readiness](MILESTONE_H4_RELEASE_READINESS.md) — LGPL FFmpeg, project export/import
- [H.3 — Distribution Compliance](MILESTONE_H3_DISTRIBUTION_PLAN.md) — FFmpeg routes, clean-VM procedure
- [H.2 — Final Report](MILESTONE_H2_FINAL_REPORT.md) — Engine teardown, GUI acceptance 140/140
- [H.1 — Final Report](MILESTONE_H1_FINAL_REPORT.md) — Initial release, navigation changes
- [H. Final Report](MILESTONE_H_FINAL_REPORT.md) — High-level summary across all milestones
- [H. Roadmap](MILESTONE_H_ROADMAP.md) — Milestone timeline and decisions

---

## docs/security/

- [Third-Party Notices](THIRD_PARTY_NOTICES.md) — GPLv3 FFmpeg, model licenses, attributions
- [Model Licenses](MODELS.md) — Whisper, YuNet, Qwen3 licensing and SHA-256 hashes
- [Security Audit](SYSTEM_AUDIT.md) — Data safety, credential handling, privacy behavior

---

## Cross-References

- `docs/GITHUB_VERSION_CONTROL_SETUP.md` — Git and GitHub setup
- `README.md` — Overview and quick start
- `pubspec.yaml` — Current version `0.1.0+5`

## Git Workflow

| Step | Command | Description |
|---|---|---|
| Check status | `git status` | View changed files |
| Pull latest | `git pull` | Update from remote |
| Create branch | `git checkout -b feature/<name>` | New feature branch |
| Stage changes | `git add <file>` | Stage modified files |
| Commit | `git commit -m "feat: <description>"` | Commit with type prefix |
| Push | `git push` | Upload to GitHub |
| Merge to main | `git merge --no-ff <branch>` | Merge completed work |
| Verify remote | `git remote -v` | Confirm remote URL |

See `docs/GITHUB_VERSION_CONTROL_SETUP.md` for the full setup report.

---

## Link Maintenance

- All links are relative to the repository root
- This index is the authoritative navigation page
- The root `README.md` links to this index
- After moving any documentation file, update all relative links and this index