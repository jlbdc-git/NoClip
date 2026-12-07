# NoClip workspace

`C:\Users\John Lloyd\Desktop\NoClip` is the **single root**. Source, models,
project data, generated videos, logs, build output and the packaged application
all live under it. Nothing NoClip owns is written to the user profile, the
Desktop, or a separate "AI-Clipper" folder any more.

## How the root is found

`engine/core/paths.py:app_root()` walks up from `engine/core/paths.py` until it
finds a folder containing both `pubspec.yaml` and `engine/`:

- development run → `NoClip\engine\...` → `NoClip\`
- packaged run → `NoClip\LATEST_APPLICATION\engine\...` → `NoClip\`

Override with the `NOCLIP_ROOT` environment variable. `NOCLIP_DATA_ROOT`
overrides only the workspace (for tests or a relocated workspace). The engine's
`--data-root` flag still wins for one process.

The Flutter app reads `settings\settings.json` **beside the engine folder**, so
it reads the same file the engine writes, before the engine exists.

## Layout

```
NoClip\
├── lib\  windows\  engine\        source code (never treated as workspace)
├── test\  integration_test\       Flutter tests
├── docs\                          documentation (this file)
├── models\                        Whisper (stt), YuNet (vision), Qwen (llm)
├── projects\                      one folder per project; project.json is authoritative
├── sources\                       imported media, copied per project
├── output\                        rendered clips and joined edit renders
│   └── <project_id>\              <render_id>.mp4 + <render_id>.json (QC verdict)
├── published\                     upload records + review-hub decisions
├── analytics\                     local metrics snapshot
├── campaigns\                     campaigns.json
├── queue\                         queue.db (persistent batch queue)
├── cache\                         probes, encodes, thumbnails, temp files
│   └── legacy\                    archived pre-consolidation scratch (safe to delete)
├── logs\                          engine.log (rotating)
├── settings\                      settings.json + autopost.json
├── .trash\                        recoverable copies of deleted projects
├── build\                         Flutter build output (regeneratable)
├── LATEST_APPLICATION\            Windows release package
└── .e2e\                          local test drivers + screenshots
```

## Project, source and render layout

Everything the clipper produces is addressed by project id; there is no second
nesting level and no copy of generated artifacts inside the engine or the
packaged application folder.

```
projects\<project_id>\     project.json transcript.json clips.json edl.json reviews.json
sources\<project_id>\      the imported source media (one per project)
output\<project_id>\       <render_id>.mp4 + <render_id>.json (plan + QC verdict)
```

`source_media`, `transcript`, `clips`, `edl` and `reviews` are the pipeline
stages of one project. Deleting a project removes every artifact NoClip
generated for it: `projects\<id>`, `sources\<id>`, `output\<id>`,
`published\<id>` and `cache\edit-<id>` (see `projects.delete`). The user's
original file is never touched.

## External dependencies (intentionally outside the root)

| Dependency | Development | Packaged release |
|---|---|---|
| Python 3.10 | `runtime\venv` or PATH (`python_path` in settings) | bundled `runtime\python` — never the system interpreter |
| FFmpeg / ffprobe | PATH or `ffmpeg_path` | bundled `runtime\bin` — never PATH |
| Flutter SDK | build tool | not shipped |
| Visual Studio / Windows SDK, GPU drivers | build/runtime prerequisites | build/runtime prerequisites |

The package in `LATEST_APPLICATION` is self-contained: `tools\package.ps1`
copies a relocatable CPython, the engine's full dependency closure, the FFmpeg
distribution and the model snapshots, then verifies the packaged interpreter
imports only from inside the package before writing `VERSION.txt`.

The dependency set is **computed, never hand-listed**:
`tools\python_package_files.py` walks `Requires-Dist` from the engine's real
imports and prints every distribution they pull in. Hand-maintained lists had
silently dropped `huggingface_hub`'s HTTP stack and `truststore`, and the
packaged app only failed later, when it tried to load a Whisper model.

After packaging, run the packaged application verifier:

```
python tools\verify_package.py            # layout, isolation, real clip, deletion
python tools\verify_package.py --keep     # also keep the render in .e2e\package
```

It drives `LATEST_APPLICATION\runtime\python\python.exe` with a PATH that has
no developer Python or FFmpeg, then imports, transcribes, discovers, renders and
deletes a real project. A package that cannot do that is not shippable.

## Archived data

`cache\legacy\pre-consolidation\` keeps only the old dev workspace's
queue/settings/log as a migration record. It is safe to delete once you are
satisfied with the migration. The abandoned stickman procedural frames that
lived beside them (`Desktop\visuals`, `cache\legacy\desktop-scratch`) are gone
with the rest of the video-generation system.
