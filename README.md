# NoClip

Local-first AI content production workstation (Phases 1-10: foundation, transcription, clip discovery, automatic editing, editor, review, batch processing, campaigns, YouTube publishing, automatic posting, analytics + hardening).

**Current version**: `0.1.0+5`

**Status**: Ready for everyday personal use on the development machine (H.6 RC2 verified: 141/141 packaged GUI checks pass, 827/827 engine tests pass, branding verified 26/26). Public distribution is DEFERRED.

## Documentation

See `docs/INDEX.md` for a complete navigation page of all project documentation.

## Quick Start

| Scenario | Command |
|---|---|
| Run from source | `flutter run -d windows` |
| Built executable | `build\windows\x64\runner\Release\NoClip.exe` |
| Build from source | `flutter build windows` |
| Verify version | `pubspec.yaml` version `0.1.0+5` |

## Core Features

- **Import**: Validate and import videos with probe checks
- **Transcribe**: faster-whisper models (tiny → large-v3) running locally
- **Clip discovery**: AI-powered scoring with optional Qwen3 LLM
- **Reframe**: 9:16 vertical with face tracking (YuNet) or center crop
- **Editor**: Non-destructive timeline with crop, gain, captions, overlays
- **Review**: Human checkpoint with named approval
- **Publish**: YouTube publishing with compliance gate
- **Batch**: Persistent queue with pause/resume/cancel/retry
- **Ranking Studio**: Evidence-backed ranking videos from project research

## Documentation Structure

- `docs/user/` — User guides and installation
- `docs/development/` — Development setup and workflow
- `docs/architecture/` — System and engine architecture
- `docs/features/` — Feature explanations and workflows
- `docs/releases/` — Release notes and version history
- `docs/milestones/` — Historical milestone reports
- `docs/security/` — Security and licensing model

## Version History

| Milestone | Version | SHA-256 | Status |
|---|---|---|---|
| H.2 | `0.1.0+2` | `DDCE008D…` | Engine teardown, GUI acceptance 140/140 |
| H.4 | `0.1.0+3` | `F002DCF3…` | LGPL FFmpeg, project export |
| H.5 RC1 | `0.1.0+4` | `DF141AAD…` | Real-media testing |
| **H.6** | **`0.1.0+5`** | **`48AC7A7B…`** | **Branding refinement, personal-use ready** |

> **H.5 baseline** (`LATEST_APPLICATION_H5_RC1`) and **all earlier candidates** are untouched.

## License

See `docs/THIRD_PARTY_NOTICES.md` for licensing and redistribution information.

## Git Version Control

The repository is initialized with Git at the project root. See `docs/GITHUB_VERSION_CONTROL_SETUP.md` for the full Git and GitHub setup report.

## Security and Privacy

- All processing happens locally on your machine
- No data is sent externally without explicit user action
- YouTube OAuth tokens are stored encrypted via Windows DPAPI
- Model weights are user-downloaded; sizes and licenses in `docs/MODELS.md`
- `.gitignore` excludes secrets, model binaries, and machine-specific artifacts

## Known Limitations (H.6)

- Live YouTube upload is **BLOCKED** (no authorised client/channel)
- Live Exa research is **BLOCKED** (no API key)
- CUDA transcription is **BLOCKED** (`cublas64_12.dll` absent); CPU path verified
- Startup takes ~20 s to usable dashboard (engine + models must start)
- Packaging copies a 2.5 GB runtime; installs are disk-heavy
- Silent/music transcript artefact: recovered `Music` token in opening segment

## Badge

[![GitHub Version Control](https://img.shields.io/badge/GitHub-Version%20Control-181717?style=for-the-badge&logo=github)](docs/GITHUB_VERSION_CONTROL_SETUP.md)