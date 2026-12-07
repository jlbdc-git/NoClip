# Milestone H.2 — workspace data safety

## What was implemented

### Restorable project export

The project list now has an **Export a restorable project backup** action
(`projects.export`). The user chooses a folder; the engine writes one zip:

```
<project-name>-<project-id>.noclip.zip
```

The archive is written to a temporary file and atomically renamed, so an
interrupted export never leaves a half-written `.noclip.zip` at the destination.

Included, with paths relative to the workspace root:

- `projects/<id>/` — project.json, transcript, reviews, edit documents and
  per-project state;
- `sources/<id>/` — imported source copy and extracted audio;
- `output/<id>/` — renders, thumbnails and QC artifacts;
- `cache/edit-<id>/` — editor scratch;
- `published/<id>/` — publication ledger;
- `published/_archive/<id>-*.json` — publication history that survives project
  deletion;
- `noclip-project-export.json` — format, schema, project id/name, export time
  and restore instruction.

Symlinks are skipped and every file is re-checked to be inside the workspace
root. The export never mutates the project or the live workspace.

### Restore procedure

1. Close NoClip.
2. Back up the current workspace.
3. Extract the `.noclip.zip` into the workspace root (the folder containing
   `projects`, `sources`, `output` and `published`).
4. Reopen NoClip. The project registry is rebuilt from
   `projects/<id>/project.json`; no database migration is required.

There is intentionally no in-app import/merge yet. Extracting over a live
project would overwrite files, so the procedure is explicit and performed while
NoClip is closed.

## Existing safeguards confirmed

- **Delete confirmation:** the project delete dialog names exactly what will be
  removed (imported copy, transcript, rendered clips, edit cache) and requires
  the explicit **Delete permanently** action.
- **Archive, not delete:** archive hides a project while keeping every file, and
  restore returns its previous status.
- **Published history:** deleting a project copies its publication ledger to
  `published/_archive/<project-id>-<timestamp>.json` before removing the
  project.
- **Atomic project metadata:** `project.json` is written with a temporary file
  and atomic replace.
- **No destructive schema migration:** H.2 added no database or file-layout
  migration.

## Verification

`engine/tests/test_project_export.py` (2/2 passed):

- exports project metadata, source media, render, edit cache, publication
  ledger and archived publication history;
- excludes unrelated projects;
- writes a readable manifest and a valid zip;
- rejects an empty destination.

## Remaining limitations

- Export is a point-in-time copy, not a transactional snapshot. Export while no
  import/render job is running for that project.
- Very large source media makes the zip correspondingly large; the UI reports
  the returned path but does not estimate size before export.
- Recovery of a project deleted without an export is not automatic. Publication
  history is preserved, but local media/renders are not.
- No automatic retention or scheduled backups. The User Guide still recommends
  manual workspace backup for full-machine recovery.
- A future in-app import should stage the archive, validate the manifest and
  project id collision policy, then move files into place; that is deliberately
  deferred rather than implemented as an unsafe overwrite.
