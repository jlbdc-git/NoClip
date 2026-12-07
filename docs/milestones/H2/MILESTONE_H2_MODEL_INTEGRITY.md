# Milestone H.2 — Whisper model integrity

## Supported variants

NoClip exposes exactly the five variants below in Settings and the project STT
control. Only the selected variant is downloaded; H.2 did not download or bundle
the unused variants.

| Variant | Hugging Face repository | Pinned revision | `model.bin` bytes | `model.bin` SHA-256 |
|---|---|---|---:|---|
| tiny | `Systran/faster-whisper-tiny` | `d90ca5fe260221311c53c58e660288d3deb8d356` | 75,538,270 | `dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1` |
| base | `Systran/faster-whisper-base` | `ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66` | 145,217,532 | `d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9` |
| small | `Systran/faster-whisper-small` | `536b0662742c02347bc0e980a01041f333bce120` | 483,546,902 | `3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671` |
| medium | `Systran/faster-whisper-medium` | `08e178d48790749d25932bbc082711ddcfdfbc4f` | 1,527,906,378 | `9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae` |
| large-v3 | `Systran/faster-whisper-large-v3` | `edaa852ec7e145841d8ffdb056a99866b5f0a478` | 3,087,284,237 | `69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1` |

These are immutable commit revisions, not moving branches. The SHA-256 values
come from the Hugging Face LFS metadata and were cross-checked against the
bundled `tiny` and `small` snapshots.

## Storage and download behavior

- Default package location: `workspace/models/stt`.
- Cache layout: `models--Systran--faster-whisper-<variant>/snapshots/<revision>/`.
- The first transcription with a variant downloads only that variant into the
  cache. The bundled package includes `tiny` and `small`; the other variants are
  downloaded on first use.
- NoClip passes the pinned `revision` to faster-whisper, so a moving `main`
  branch cannot silently change the model.
- A verified marker (`.noclip-integrity.json`) caches the expensive
  `model.bin` hash keyed by file size and modification time. Small support
  files are size-checked on every load.

## Corruption and incomplete-download handling

Before loading a model, NoClip checks:

1. The pinned snapshot directory exists.
2. `config.json`, `tokenizer.json`, `vocabulary.txt` (where applicable) and
   `model.bin` exist with the expected byte sizes.
3. `model.bin` matches the pinned SHA-256. An unchanged marker avoids rehashing
   a multi-gigabyte file on every transcription.

Failures are explicit engine errors:

- `STT_MODEL_INCOMPLETE` — missing file or wrong size.
- `STT_MODEL_CORRUPT` — `model.bin` hash mismatch.
- `STT_MODEL_UNSUPPORTED` path — the variant is not in the supported policy
  list (rejected before any download).

Recovery instructions are included in the error details. NoClip deliberately
does **not** delete model files automatically: a model cache can be shared or
user-managed, and silent deletion would be destructive.

Recommended recovery:

1. Close NoClip.
2. Delete the reported snapshot directory.
3. Retry the transcription; the pinned model downloads again.

## Verification performed

- `engine/tests/test_model_integrity.py`: 5/5 passed.
  - valid snapshot verified and marker cached;
  - missing file rejected as incomplete;
  - truncated model rejected as incomplete;
  - wrong hash rejected as corrupt without deleting the file;
  - unsupported variant rejected before download.
- Bundled `small` and `tiny` snapshots match their pinned revisions and
  `model.bin` SHA-256 values.
- No extra model variants were downloaded for this milestone.

## Remaining limitation

A first download that is interrupted before any snapshot directory exists is
handled by faster-whisper/huggingface_hub retry behavior; NoClip reports an
incomplete model once a partial pinned snapshot is present. A future download
manager could verify the Hugging Face ETag before publishing the snapshot, but
that is outside H.2's stabilization scope.
