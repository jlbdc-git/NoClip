# Milestone H.2 — FFmpeg licensing audit

Status: **BLOCKED for redistribution. Not legal advice.**

## Exact bundled artifacts

| Artifact | Path | SHA-256 |
|---|---|---|
| FFmpeg | `runtime/bin/ffmpeg.exe` | `589E50B766D251AFDF181DD664D40BD94407E200B019989FD7468C7D118A28D0` |
| FFprobe | `runtime/bin/ffprobe.exe` | `02264DFA4F56BAAA31E443ECE8AA16D397F6B008200E7FD184D22B9009E75FD3` |

Both report:

```
ffmpeg version 9.0.2-full_build-www.gyan.dev
built with gcc 16.2.0 (Rev3, Built by MSYS2 project)
```

The binaries are statically linked. `ffmpeg -L` reports:

> ffmpeg is free software; you can redistribute it and/or modify it under the
> terms of the GNU General Public License as published by the Free Software
> Foundation; either version 3 of the License, or (at your option) any later
> version.

## Enabled configuration that determines the obligation

The build configuration contains, among others:

```
--enable-gpl
--enable-version3
--enable-static
--enable-libx264
--enable-libx265
--enable-libxvid
--enable-libxavs2
--enable-libdavs2
--enable-libxevd
--enable-libxeve
```

`--enable-gpl` makes the resulting binary GPL-covered. `--enable-version3`
selects GPLv3-or-later terms. `--enable-static` means the GPL libraries are
inside the executable rather than separate dynamically loaded components.
libx264 and libx265 are the clearest additional GPL components; the full build
also includes other GPL and LGPL libraries.

## Obligations if this binary is redistributed

Distributing the current `ffmpeg.exe` / `ffprobe.exe` with NoClip is conveying
a GPLv3 binary. At minimum, a distributor must:

1. Convey the complete corresponding source for the exact binaries, including
   FFmpeg, the enabled GPL libraries, build scripts and the scripts used to
   control compilation and installation.
2. Convey the GPLv3 license text and the notices required by the GPL and by
   the licenses of the bundled libraries.
3. Provide a valid written offer for corresponding source where the GPL permits
   that route instead of shipping source directly. The offer must be legally
   valid for the required period and must identify the exact version.
4. Preserve copyright and license notices; do not add restrictions on the
   GPL-covered work beyond those the GPL allows.
5. Ensure the source actually corresponds to the binaries distributed. A link
   to an upstream tarball is not automatically the complete corresponding
   source for a third-party build with its own patches and configuration.

NoClip invokes FFmpeg as a separate process. That avoids automatically
relicensing NoClip's own Flutter/Dart code, but it does **not** remove the
obligations attached to distributing the FFmpeg binaries themselves.

## What the current package contains

`LATEST_APPLICATION` contains the two binaries but no consolidated GPLv3 text,
no exact corresponding source, no build scripts for this gyan.dev build and no
written source offer. Adding only a README sentence would not satisfy the
source obligation. The current package is therefore **not cleared for public
distribution**.

This audit does not assert that the current distribution model is illegal; it
asserts that compliance has not been established and cannot be claimed from the
available evidence.

## Options evaluated

### Option A — ship GPLv3 source and notices (not implemented)

Keep the current encoder behavior and package:

- the exact corresponding source for FFmpeg 9.0.2 and every GPL library in this
  build;
- the gyan.dev build scripts/patches and configuration;
- GPLv3 and third-party license texts;
- a reviewed source offer and compliance statement.

This preserves output quality and codec behavior. It requires legal review and
a source archive much larger than the binary package. This is the least risky
technical change but was not completed in H.2.

### Option B — LGPL-compatible FFmpeg build (not implemented)

Build or obtain FFmpeg without `--enable-gpl` / `--enable-version3`, without
libx264, libx265, libxvid and other GPL-only components, and dynamically link
LGPL libraries. NoClip currently asks FFmpeg for `libx264` in the render and
ranking paths, so this option requires a validated encoder replacement
(for example a hardware encoder or an LGPL-compatible software encoder) plus
quality and compatibility testing. It would change production output and is not
safe to slip into a stabilization build without a full render regression pass.

### Option C — commercial licenses

Obtain appropriate commercial licenses for GPL-only components such as x264 and
x265, and confirm that every other enabled component is compatible with the
intended distribution. This is a commercial/legal action, not a code change.

## H.2 decision

- The current package is **not** declared distributable.
- No encoder or build configuration was changed, because that would alter
  validated production behavior and lacks a new render/quality test pass.
- No claim of legal compliance is made. A legal review and a source-offer or
  LGPL build decision remain release blockers.
- The factual notice in `THIRD_PARTY_NOTICES.md` is transparency, not a
  compliance fix, and must not be presented as one.

## Evidence commands

```powershell
runtime\bin\ffmpeg.exe -version
runtime\bin\ffmpeg.exe -buildconf
runtime\bin\ffmpeg.exe -L
Get-FileHash runtime\bin\ffmpeg.exe -Algorithm SHA256
Get-FileHash runtime\bin\ffprobe.exe -Algorithm SHA256
```
