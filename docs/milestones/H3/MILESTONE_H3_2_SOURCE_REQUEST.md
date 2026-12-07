# Milestone H.3.2 — Formal FFmpeg Source Request

Date: 2026-11-12
Status: **AUTHORIZED — DRAFT PREPARED; NOT SENT**
Response cutoff: **2026-11-26 18:00 UTC**
Package under review: H.2 `LATEST_APPLICATION`, unchanged

This document is a ready-to-send request and evidence attachment. It does not
send email, change the encoder, rebuild the app, or modify the H.2 package. The
sender must replace the bracketed identity fields and send from NoClip's official
email/domain, as the provider requires.

## 1. Cutoff and decision rule

The provider request is assumed to be sent on **2026-11-12**. Counting the next
business day as day 1:

| Business day | Date |
|---|---|
| 1 | 2026-11-13 |
| 2 | 2026-11-16 |
| 3 | 2026-11-17 |
| 4 | 2026-11-18 |
| 5 | 2026-11-19 |
| 6 | 2026-11-20 |
| 7 | 2026-11-23 |
| 8 | 2026-11-24 |
| 9 | 2026-11-25 |
| 10 | 2026-11-26 |

**Cutoff: 2026-11-26, 18:00 UTC.** Weekends are excluded. No holiday adjustment
is assumed; the provider may request an extension before the cutoff.

At the cutoff:

- **Complete matching bundle received and verified:** Option A may proceed to
  legal review. It is not automatically approved for distribution.
- **No response, refusal, or incomplete bundle:** Option A is not approved.
  Do not distribute the current FFmpeg binaries. Present Option B for explicit
  approval.
- **No automatic Option B implementation.** Encoder/package work requires a
  separate approval.

If the request is sent after 2026-11-12, preserve ten business days from the
actual send date and update the cutoff before sending.

## 2. Email draft

**To:** `builds@gyan.dev`

**Subject:** Formal GPLv3 corresponding-source request: `ffmpeg-9.0.2-full_build.7z`

**Body:**

> Hello Gyan,
>
> I am [NAME], [TITLE] at [ORGANIZATION], publisher of NoClip, a Windows desktop
> application. We are preparing a controlled beta and request the complete
> corresponding source and build materials for the FFmpeg/FFprobe binaries we
> distribute.
>
> We are not asking for a legal opinion. We are requesting the source, build
> inputs, notices and written source offer needed to meet the GPLv3 requirements
> for this specific third-party build.
>
> **Application and organization**
>
> - Product: NoClip 0.1.0+2, Windows 10/11 x64 desktop application
> - Organization/legal entity: [ORGANIZATION]
> - Official website/app link: [OFFICIAL URL]
> - Official contact: [NAME], [TITLE], [OFFICIAL EMAIL]
> - Distribution: NoClip invokes the FFmpeg and FFprobe executables as separate
>   processes from its bundled runtime. NoClip's own source is separate and is
>   not derived from FFmpeg.
>
> **Exact build identity**
>
> - Provider build: `9.0.2-full_build-www.gyan.dev`
> - Provider archive: `ffmpeg-9.0.2-full_build.7z`
> - Archive SHA-256:
>   `F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`
> - Archive size: 168,971,636 bytes
> - FFmpeg executable SHA-256:
>   `589E50B766D251AFDF181DD664D40BD94407E200B019989FD7468C7D118A28D0`
> - FFprobe executable SHA-256:
>   `02264DFA4F56BAAA31E443ECE8AA16D397F6B008200E7FD184D22B9009E75FD3`
> - FFmpeg source commit identified by the build page and README:
>   `946fcce07b`
> - Compiler: GCC 16.2.0 (Rev3, MSYS2)
> - Configuration: attached `MILESTONE_H3_2_FFMPEG_BUILDCONF.txt`
> - Archive README SHA-256:
>   `E7DB34704804ED8844E837714EEBBF843CA0A499555541DF9E47FA2CC033DCB1`
> - Archive GPLv3 `LICENSE` SHA-256:
>   `8CEB4B9EE5ADEDDE47B31E975C1D90C73AD27B6B165A1DCD80C7C545EB65B903`
>
> **Materials requested**
>
> Please provide, or point us to, a matching bundle containing:
>
> 1. The exact FFmpeg 9.0.2 source used, identified by commit `946fcce07b`,
>    with a source archive and SHA-256.
> 2. The exact build scripts/recipes, including the commit or tag of the build
>    system used for this binary.
> 3. All patches and generated/configuration inputs applied to FFmpeg or its
>    dependencies.
> 4. The source and exact revisions for every statically linked dependency,
>    including transitive dependencies. The archive README lists versions,
>    including `x264 v0.165.3223` and `x265 4.3-45-g116b875`; please confirm the
>    complete list and provide the matching source revisions.
> 5. The source for libx264 and libx265 at the exact revisions and with any
>    patches used, plus the build options applied to each.
> 6. The exact MSYS2/UCRT64 toolchain package manifest and build environment
>    details needed to reproduce the compiler/linker behavior.
> 7. All copyright and license notices for FFmpeg and every bundled dependency,
>    including the x264 and x265 license texts. The public archive contains only
>    the GPLv3 text.
> 8. A written source offer or stable source-download location that is valid for
>    the required period, identifies this exact build and explains how the
>    corresponding source will be provided to recipients.
> 9. Any build logs, dependency lockfile or reproducible-build records that
>    identify the exact inputs.
> 10. A statement of whether the distributed binaries can be reproduced from
>     the supplied materials, and if not, what additional inputs are required.
>
> We have reviewed the public archive README, the support repository and the
> release assets. They identify the FFmpeg commit and dependency versions, but
> we could not locate the matching build scripts, patches, dependency sources,
> toolchain manifest, complete third-party notices or a written source offer.
> The FFmpeg source link alone is not sufficient for this third-party static
> build.
>
> Please provide the materials as an archive with SHA-256 values and a manifest.
> If a fee applies for source materials or a custom build, please state the
> amount and terms. If any requested item is unavailable, please identify it and
> explain why, so we can assess the remaining options accurately.
>
> We would appreciate a response by **2026-11-26 18:00 UTC**. If we do not
> receive a complete matching bundle by then, we will evaluate an alternative
> FFmpeg configuration and will not distribute these binaries until the source
> position is cleared.
>
> We can provide the NoClip package, source-review information and organization
> verification on request. Please tell us the preferred transfer method for
> large source archives.
>
> Regards,
>
> [NAME]
> [TITLE]
> [ORGANIZATION]
> [OFFICIAL EMAIL]
> [OFFICIAL URL]

## 3. Build identity

| Item | Value |
|---|---|
| Application | NoClip `0.1.0+2` |
| Application EXE SHA-256 | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` |
| FFmpeg version | `9.0.2-full_build-www.gyan.dev` |
| FFmpeg SHA-256 | `589E50B766D251AFDF181DD664D40BD94407E200B019989FD7468C7D118A28D0` |
| FFprobe SHA-256 | `02264DFA4F56BAAA31E443ECE8AA16D397F6B008200E7FD184D22B9009E75FD3` |
| Provider archive | `ffmpeg-9.0.2-full_build.7z` |
| Archive SHA-256 | `F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13` |
| Archive size | 168,971,636 bytes |
| FFmpeg source commit | `946fcce07b` |
| Compiler | GCC 16.2.0 (Rev3, MSYS2) |
| UCRT64 toolchain | Confirmed by provider changelog; exact package manifest not supplied |
| README SHA-256 | `E7DB34704804ED8844E837714EEBBF843CA0A499555541DF9E47FA2CC033DCB1` |
| GPLv3 LICENSE SHA-256 | `8CEB4B9EE5ADEDDE47B31E975C1D90C73AD27B6B165A1DCD80C7C545EB65B903` |

## 4. Source availability matrix

Statuses are limited to **AVAILABLE**, **MISSING**, **UNVERIFIED** and **NOT
APPLICABLE**. “Available” means the item itself is available, not that the whole
bundle is compliant.

| Required item | Status | Evidence | Requested provider action |
|---|---|---|---|
| Exact FFmpeg source revision | **AVAILABLE** | Build page and README identify `946fcce07b` | Confirm the commit and provide a source archive/checksum |
| FFmpeg source archive | **AVAILABLE** | Public upstream source; not included in NoClip | Confirm that upstream source at this commit matches the build |
| Provider build scripts | **UNVERIFIED** | `GyanD/codexffmpeg` has only `.github/` and `README.md`; no build system | Provide the exact scripts/recipe and their commit/tag |
| Provider patches | **UNVERIFIED** | No patch set or patch log in the inspected materials | List and provide every patch, or confirm none were used |
| Dependency versions | **AVAILABLE** | README lists 79 versions, including x264 and x265 | Confirm the list is complete for this exact archive |
| Exact dependency source revisions | **UNVERIFIED** | Version strings are not a complete source manifest | Provide exact commits/tags and source archives |
| x264 / x265 source | **UNVERIFIED** | Upstream source exists; exact matching revisions/patches not supplied | Provide exact revisions, patches, build flags and license texts |
| Build configuration | **AVAILABLE** | `ffmpeg -buildconf` from the exact binary; README summary | Confirm the attached configuration matches the archive |
| Compiler identity | **AVAILABLE** | GCC 16.2.0 (Rev3, MSYS2) | Confirm the compiler package and version |
| Exact toolchain/package manifest | **UNVERIFIED** | No MSYS2/UCRT64 package list or build-environment record | Provide the package manifest and environment settings |
| Third-party license texts | **MISSING** | Archive contains GPLv3 only; no x264/x265 or other notices | Provide all dependency notices and license texts |
| Written source offer | **MISSING** | No offer or stable source-download terms for this build | Provide a valid written offer or stable location |
| Build logs / reproducibility record | **MISSING** | No logs, lockfile or reproducibility record | Provide logs/lockfile or state that none exist |
| Complete corresponding-source package | **MISSING** | No matching public/provider-supplied bundle | Provide or point to the complete bundle |
| Provider statement about source | **AVAILABLE** | Official issues direct requests to an official email; #255 says the 9.0.2 essentials request continued via email | Confirm this request is the correct channel for the full build |
| Materials sufficient to reproduce | **MISSING** | Source pointer, versions and config alone cannot rebuild the static binary | State what else is required and provide it |

## 5. Attachments and evidence

Prepare these with the email:

1. `docs/MILESTONE_H3_2_SOURCE_REQUEST.md` — this request and matrix.
2. `docs/MILESTONE_H3_2_FFMPEG_BUILDCONF.txt` — exact `ffmpeg -version`,
   `ffmpeg -buildconf` and `ffprobe -version` output from the bundled binaries.
3. Optionally, `THIRD_PARTY_NOTICES.md` and the H.2 `release-manifest.json` for
   application identity. Do not attach the full 2.61 GiB package unless the
   provider asks for it.
4. Do not attach private keys, credentials, user data or unrelated source.

## 6. Send checklist

- [ ] Replace `[NAME]`, `[TITLE]`, `[ORGANIZATION]`, `[OFFICIAL EMAIL]` and
      `[OFFICIAL URL]` with verified organization details.
- [ ] Send from the organization's official email/domain; the provider
      explicitly requires this.
- [ ] Keep the exact subject line and include the archive and binary hashes.
- [ ] Attach the build configuration and this matrix.
- [ ] Record the sent timestamp, sender, recipient, subject and Message-ID.
- [ ] Schedule a follow-up for **2026-11-19 18:00 UTC**.
- [ ] Calendar the cutoff: **2026-11-26 18:00 UTC**.
- [ ] On receipt, store the bundle outside the release package, verify its
      SHA-256, and do not execute untrusted source/build scripts.
- [ ] Compare the delivered README, configuration, dependency manifest and
      binary hashes with this request.
- [ ] If incomplete, request the missing items once; do not extend the cutoff
      without recording why.
- [ ] At cutoff, record **A COMPLETE / A INCOMPLETE / A NO RESPONSE** and obtain
      approval before any encoder or package change.

## 7. Compliance boundary

This request does not assert that the current package is compliant. It does not
assert that the provider will supply the materials. No source files have been
invented, no newer dependency versions have been substituted, and no provider
response has been fabricated. The current FFmpeg binaries remain **not cleared
for redistribution** until a complete matching bundle is received, verified and
legally reviewed.
