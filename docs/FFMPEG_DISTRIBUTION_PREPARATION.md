# FFmpeg distribution preparation

**Status: `DEFERRED — PUBLIC DISTRIBUTION NOT CURRENTLY PLANNED`**

NoClip is currently prepared for personal use, not public redistribution. This
page records what ships today and what would still be required *if* public
distribution is ever considered. It is **not** a legal clearance, and nothing
here should be read as one.

## 1. Current build

| Item | Value |
|---|---|
| Version string | `n9.0.2-57-gd838f9f9ae-20261112` |
| Provider / variant | BtbN `win64-lgpl-shared-9.0` |
| Compiler | `gcc 16.2.0 (crosstool-NG 1.29.0.36_fbb6372)` |
| Reported licence | **LGPL v3 or later** (`--enable-version3`) |
| Location in package | `runtime/bin/ffmpeg.exe`, `runtime/bin/ffprobe.exe` |
| Bundled libraries | 7 DLLs: `avcodec-63`, `avdevice-63`, `avfilter-12`, `avformat-63`, `avutil-61`, `swresample-7`, `swscale-10` |
| Licence text shipped | `runtime/bin/FFMPEG_LICENSE.txt` |

## 2. Configuration of record

`--enable-gpl` is **absent**. `--enable-version3`, `--enable-shared`,
`--disable-static`, `--enable-iconv`, `--enable-zlib`, `--enable-libxml2`,
`--enable-fontconfig`, `--enable-libfreetype`, `--enable-libharfbuzz`,
`--enable-libfribidi`, `--enable-lcms2`, `--enable-libdav1d`,
`--enable-libvpx`, `--enable-libaom`, `--enable-libsvtav1`,
`--enable-libwebp`, `--enable-libass`, `--enable-libmp3lame`,
`--enable-libopus`, `--enable-libvorbis`, `--enable-libopenh264`,
`--enable-libvpl`, `--enable-amf`, `--enable-ffnvcodec`,
`--enable-cuda-llvm`, `--disable-libxcb`, `--disable-xlib`.

Explicitly disabled and relevant: `--disable-libx264`, `--disable-libx265`,
`--disable-libxvid`, `--disable-libxavs2`, `--disable-fdk-aac`,
`--disable-whisper`, `--disable-libdrm`, `--disable-libpulse`.

### What NoClip actually uses

- **Filters:** `gblur`, `colorlevels`, `hue` (all present). GPL-only filters
  such as `boxblur`, `eq` and `cropdetect` are **absent** and never called.
- **Encoder:** `auto` resolves to **`h264_mf`** (Media Foundation). Other
  exposed encoders include `h264_nvenc`, `h264_amf`, `h264_qsv`,
  `libopenh264`. Requesting an unavailable encoder (for example `libx264`)
  fails with `ENCODER_UNAVAILABLE` instead of silently changing encoder.
- **Demux/decode:** H.264/AAC MP4 input; PCM/AAC audio for QC.

## 3. Third-party components of note

Components carrying their own licence and/or patent terms include (not
exhaustive): `libopenh264`, `libaom`, `libdav1d`, `libvpx`, `SVT-AV1`,
`libass`, FreeType, HarfBuzz, FriBidi, libxml2, zlib, libmp3lame, libopus,
libvorbis, libwebp, lcms2, Vulkan-adjacent loaders, and the mingw-w64 runtime.

Their licences are **not** inventoried in the current package beyond the
FFmpeg LGPL text.

## 4. What exists today

- The exact FFmpeg commit and BtbN build scripts are preserved outside the
  package in `.h4_ffmpeg/` (commit archive plus build scripts).
- `runtime/bin/FFMPEG_LICENSE.txt` (LGPLv3) ships in the package.
- `THIRD_PARTY_NOTICES.md` exists in the repository and states that
  redistribution is not cleared.
- The build configuration above is reproducible from the BtbN recipe.

## 5. What is missing for public distribution

1. A pinned **corresponding source** bundle for FFmpeg *and* every bundled
   dependency, at the exact versions used by this binary.
2. A complete third-party **notice inventory** with each licence text.
3. The exact **toolchain** and build inputs (crosstool-NG configuration,
   patch set, environment) used by the provider.
4. Written offers / instructions for obtaining source, placed where the
   binaries are distributed.
5. A review of **patent-encumbered** codecs (H.264/AVC, AAC, AV1) for the
   intended distribution model.
6. Legal review of the above.

## 6. Future actions (if distribution is pursued)

- Generate the source bundle from the pinned provider recipe and archive it
  with the release.
- Produce `THIRD_PARTY_NOTICES.md` from the licence metadata of every bundled
  library.
- Publish the source offer alongside the installer.
- Re-run the licence/patent review before any public binary is published.

Until then, NoClip continues to ship this LGPL build unmodified, and no claim
of distribution compliance is made.
