# AI Models — Policy & Candidates

Phase 1 loads **no AI models**. This document fixes the policy used from
Phase 2 onward and pre-screens the candidate models. Nothing below is
claimed to be verified until its checklist is filled in at integration time.

## Policy (applies to every model, no exceptions)

Before a model is downloaded or loaded, this checklist must be complete and
stored with the model entry:

1. **Licence** — exact licence name + URL; commercial-use allowed or
   explicitly gated (if gated: documented, user warned, app refuses to
   enable it without acknowledgement).
2. **Publisher & repository** — canonical org/repo + pinned revision hash;
   models are never pulled from unpinned "latest" tags.
3. **Dependencies** — runtime requirements (CUDA, cuDNN, CTranslate2, etc.)
   and their licences.
4. **Hardware footprint** — VRAM at chosen quantisation, RAM, first-load
   download size.
5. **Security** — does loading it execute arbitrary code (pickle/`trust_remote_code`)?
   Prefer safetensors / CTranslate2 formats. Anything needing
   `trust_remote_code=True` is refused unless the code was reviewed.
6. **Verification** — sha256 of downloaded files checked against the
   repository's published values where available.
7. **Fallback** — documented CPU fallback path if the GPU/VRAM path fails.

Models load **sequentially** (load → use → unload) because the target GPU
has 4 GB VRAM. The engine will refuse to load a second heavy model while one
is resident.

## Candidates (to be verified at integration time — do NOT trust this table
without running the checklist)

| Role | Candidate | Initial licence notes | Status |
|---|---|---|---|
| Speech-to-text | faster-whisper (CTranslate2 port of openai-whisper) | MIT (both codebases); model weights MIT | **VERIFIED in Phase 2 — see below** |
| Language analysis | Qwen3 small/quantised (e.g. 4B–8B) | Apache-2.0 family | **VERIFIED (0.6B variant) in Phase 3 — see below** |
| Speaker diarisation | pyannote segmentation/embedding | **gated + commercial restrictions** — requires HF account acceptance; may be unsuitable → evaluate alternatives (e.g. NeMo sortformer, community ports) and document | **to verify, likely replacement needed** |
| Vision (faces/persons) | lightweight detector (e.g. SCRFD/RetinaFace-class, YOLOv8n-face-class) | varies per repo | **VERIFIED (YuNet) in Phase 4 — see below** |
| Caption/text rendering | none (deterministic FFmpeg/libass) | – | n/a |

## Vision — YuNet face detector: VERIFIED (Phase 4, 2026-10-05)

- **Model**: `opencv/opencv_zoo`, file
  `models/face_detection_yunet/face_detection_yunet_2023mar.onnx`
- **Licence**: **MIT** (OpenCV Zoo; detector by Shiqi Yu et al., 2023Mar)
- **Size**: 232,589 bytes
- **Integrity**: stored in **Git LFS**, so the raw/jsDelivr paths return a
  131-byte pointer. It is fetched from GitHub's LFS content host
  (`media.githubusercontent.com/...`) and verified against the LFS object id:
  sha256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`
  (plus the exact size). A short or mismatched download is deleted and the
  next mirror is tried; on total failure the render degrades to a centre
  crop rather than pretending tracking happened.
- **Runtime**: `opencv-python` 4.14.0 (`engine/requirements-vision.txt`),
  an *optional* dependency. Analysis frames are resized to 320 px wide and
  passed to `cv2.FaceDetectorYN_create` with `score_threshold=0.6`.
- **Verified in use**: loaded on the dev machine and confirmed to detect
  faces in real photographs (5 and 13 faces respectively) at a reported
  centre of `cx_norm ≈ 0.26` for a left-of-frame subject. A render driven by
  that track produces the expected non-centred crop.
- **Cost**: 232 KB on disk, milliseconds per frame, CPU only — negligible
  next to the FFmpeg encode.

## Language analysis — Qwen3-0.6B GGUF: VERIFIED (Phase 3, 2026-10-05)

- **Model**: official `Qwen/Qwen3-0.6B-GGUF`, file `Qwen3-0.6B-Q8_0.gguf`
  (the official org publishes Q8_0 only; third-party Q4 mirrors were
  rejected in favour of the canonical source + published checksum).
- **Licence**: Apache-2.0 (repo card + LICENSE file) — commercial use OK.
- **Integrity**: sha256 pinned in code and verified after download:
  `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`,
  size 639,446,688 bytes. `models/llm/manifest.json` records repo, file,
  checksum, size, licence, url, verified-at.
- **Runtime**: llama-cpp-python 0.3.19 (MIT), prebuilt CPU wheel from the
  maintainer's index (`engine/requirements-llm.txt`). CPU-only on the dev
  machine; a CUDA build can be swapped in later without engine changes.
- **Footprint (measured)**: ~610 MB disk, loads in ≈1 s (14 threads),
  n_ctx 4096. E2E: download 62.5 s, 2 candidates scored + load + unload in
  67.1 s total job time on CPU.
- **Prompting**: Qwen3 chat template with thinking disabled (`/no_think`
  system marker + empty `<think>` prefill + stop tokens); replies parsed
  leniently (`strip_think_blocks` + first-JSON-object extraction).
- **Security**: GGUF weights, no pickle, no `trust_remote_code`; scoring is
  local — transcript text never leaves the machine.
- **Open items**: revision pinning is by model file (no per-revision tag in
  the official GGUF repo); if Qwen republishes with different bytes the
  size/sha256 check catches it and the engine refuses to load.

## Speech-to-text — faster-whisper: VERIFIED (Phase 2, 2026-10-05)

- **Licences**: faster-whisper code MIT (github.com/SYSTRAN/faster-whisper);
  CTranslate2 MIT; Whisper model weights MIT (openai-whisper, mirrored as
  Systran/faster-whisper-* in CTranslate2 format). Commercial use allowed.
- **Pinned versions**: `faster-whisper==1.2.1` (pulls ctranslate2 4.8.2,
  onnxruntime MIT, av BSD-3, tokenizers Apache-2.0) — see
  `engine/requirements.txt`.
- **Dependencies / runtime**: pure CPU path works with no extra DLLs. The
  CUDA path additionally requires the CUDA 12 runtime (cuBLAS
  `cublas64_12.dll`, cuDNN) which ctranslate2 does **not** bundle. On the
  dev machine (RTX 2050, driver 591.86) cuBLAS 12 is absent, so the engine
  probes it at startup and selects CPU — the `stt` diagnostic and UI state
  this explicitly.
- **Hardware footprint (measured on dev machine)**: tiny model, int8, CPU:
  ≈5× realtime on the ~15 s E2E clip (device=cpu, compute=int8). GPU
  (int8_float16) unmeasured here — cuBLAS missing; budget table above
  remains the plan for GPU machines.
- **Download**: first use of a model fetches it from Hugging Face into
  `<data_root>/models/stt/<model>/` via faster-whisper's downloader; size
  tiny ≈ 75 MB, small ≈ 460 MB (HF model-card figures). Downloads only
  happen when the user starts a transcription (never silent).
- **Security**: CTranslate2 model format, no pickle execution, no
  `trust_remote_code`.
- **Open items (tracked in docs/PHASES.md)**: checksum verification of
  downloaded weights + pinned revision hashes (currently by model-name
  tag), and a UI-visible download manager with licence gate.

## VRAM budget sketch (target hardware: RTX 2050, 4 GB)

- faster-whisper small/medium int8: ~1–2.5 GB
- Qwen 4B Q4: ~2.5–3 GB (fits only after Whisper is unloaded)
- Vision detector (n-class small): ~0.3–0.8 GB, concurrent with neither LLM
- Never loaded simultaneously; the engine enforces one heavy model resident.

## Model storage & integrity

- Weights live in `<data_root>/models/<role>/<model>@<revision>/`.
- A `manifest.json` per model records: repo, revision hash, licence,
  sha256s, quantisation, measured VRAM, and the checklist above.
- Downloads show explicit progress in the UI, are resumable, and never run
  silently. Network activity is always indicated in the UI while active.
