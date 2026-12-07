# Third-party notices

NoClip bundles third-party software. This file records the known components and
their licensing status. It is not a legal opinion and is not a substitute for
the license texts or for a compliant source offer.

## FFmpeg / FFprobe

- Version: `9.0.2-full_build-www.gyan.dev`
- Files: `runtime/bin/ffmpeg.exe`, `runtime/bin/ffprobe.exe`
- SHA-256:
  - `FFMPEG.EXE`: `589E50B766D251AFDF181DD664D40BD94407E200B019989FD7468C7D118A28D0`
  - `FFPROBE.EXE`: `02264DFA4F56BAAA31E443ECE8AA16D397F6B008200E7FD184D22B9009E75FD3`
- Build: GCC 16.2.0, static, `--enable-gpl --enable-version3`, including
  libx264 and libx265.
- License reported by the binary: GNU General Public License, version 3 or
  later.
- Upstream project: <https://ffmpeg.org/>
- Build provider: <https://www.gyan.dev/ffmpeg/builds/>
- Provider binary archive:
  <https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-full_build.7z>
  SHA-256: `F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`
- Provider's FFmpeg source pointer for this release:
  <https://github.com/FFmpeg/FFmpeg/commit/946fcce07b>

The provider archive was verified at the published SHA-256
`F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`.
Its `README.txt` (SHA-256
`E7DB34704804ED8844E837714EEBBF843CA0A499555541DF9E47FA2CC033DCB1`)
documents the FFmpeg commit and 79 external library versions, including
`x264 v0.165.3223` and `x265 4.3-45-g116b875`. Version numbers are not source
code, and the README does not include build scripts, patches, a dependency
source manifest, a toolchain manifest or third-party license texts. Its only
license file is the GPLv3 text (SHA-256
`8CEB4B9EE5ADEDDE47B31E975C1D90C73AD27B6B165A1DCD80C7C545EB65B903`).

The current package does **not** include the complete corresponding source,
the provider's dependency/build-script bundle, third-party notices, or a
reviewed written source offer for this build. The public release assets and
support repository inspected contain binaries, a README and GPLv3 text; the
linked FFmpeg commit alone is not a complete corresponding-source bundle for
this third-party build. The provider directs source requests to an official
email address, and one 9.0.2 essentials request was continued privately. NoClip
has not sent that request, and no delivery is assumed. Redistribution is
therefore **not cleared**.

H.3.1 finds Option A **not currently achievable**; it remains conditional on a
complete provider delivery and legal review, with Option B as the fallback. No
encoder or package change has been made. See
`docs/MILESTONE_H3_DISTRIBUTION_PLAN.md` §7 and
`docs/MILESTONE_H2_FFMPEG_LICENSING.md`.

### H.4 LGPL distribution candidate — not yet cleared

The H.4 release candidate uses a separate LGPL shared build from BtbN rather
than the H.2 GPL build:

- Version: `n9.0.2-57-gd838f9f9ae-20261112` (`ffmpeg-n9.0-latest-win64-lgpl-shared-9.0`)
- Provider: <https://github.com/BtbN/FFmpeg-Builds/releases/tag/latest>
- Binary archive SHA-256: `B1FAADD1EA9C4FE3FB9B059B1F268F57ED111DBEBFEDA66700C85E12D1BD1C23`
- `ffmpeg.exe` SHA-256: `3E9E91543F189FD1B279E7EA74D952204C2B3A0F48D9E1B1375B230907925689`
- `ffprobe.exe` SHA-256: `C6747CD04C9BB2D3BB4EA8FB3635F4A8EEF01EDB21382349DEF77124C535BDA5`
- Configuration explicitly has `--disable-libx264 --disable-libx265
  --disable-libxvid --disable-libxavs2` and no `--enable-gpl`.
- `LICENSE.txt` is LGPL v3; the package copies it to
  `runtime/bin/FFMPEG_LICENSE.txt`.
- FFmpeg source snapshot: commit `d838f9f9ae`, archive SHA-256
  `5EBE892A022AD5C8D9249ECE2A2F586854B57D04E8210E67C260BE2264B93325`.
- BtbN build-script snapshot (`latest`): SHA-256
  `EE1EE022A129B2289A565090D40029980D4FBB385C2B552F5563B22450E0F2BF`.

FFmpeg 9.0 marks the `boxblur`, `eq` and `cropdetect` filters as
GPL-dependent, so they are absent from this LGPL build. The shipped engine
does not invoke them. It uses `gblur`, `colorlevels` and `hue` for the fit
backdrop, and a decoded-frame content scan instead of `cropdetect`.

Redistribution is **not cleared yet**. The archive includes many LGPL-compatible
external libraries (for example libass, FreeType, HarfBuzz, FriBidi, dav1d,
SVT-AV1, libvpx and OpenH264). The binary distribution does not include a
pinned source archive for every such dependency, its exact build scripts, or a
complete notice bundle. The FFmpeg and build-script snapshots above are a
starting point, not a substitute for those materials or legal review. `libx264`
is genuinely absent, so NoClip resolves `h264_mf` through Media Foundation when
`h264_encoder` is `auto`; that changes licensing but does not by itself prove
that every remaining library is cleared for redistribution.

## Python runtime and packages

The package includes CPython 3.10.11 and its installed dependencies. Their
license metadata is present in the copied package metadata under
`runtime/python/Lib/site-packages/*.dist-info`. A consolidated notice bundle is
still required before public distribution.

## Whisper model weights

Speech-to-text uses faster-whisper with the MIT-licensed Whisper model weights
from `Systran/faster-whisper-*` on Hugging Face. The package bundles the `small`
and `tiny` snapshots used by the tested configuration. Model revisions and
SHA-256 values are recorded in `docs/MILESTONE_H2_MODEL_INTEGRITY.md`.
