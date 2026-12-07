"""Fetch the real-world validation media set from Wikimedia Commons.

The validation set is deliberately made of *real* footage rather than
synthetic clips: public single-person interviews, an archival 4:3 interview,
crowd footage, a children's animation, a game capture, an aerial establishing
shot, and street traffic. Every file is freely licensed (CC0 / PD / CC BY /
CC BY-SA); the licence and author of each one is written to ``manifest.json``
next to the downloads so the set can be redistributed or audited later.

    python tools/fetch_validation_media.py --list     # show the set
    python tools/fetch_validation_media.py            # download + normalise

Each download is trimmed to at most ``MAX_SECONDS`` and re-encoded to a plain
H.264/AAC MP4 at its original frame size (capped at 1280 wide) so every
category goes through the product's ordinary import path. Anything already
present is skipped, so the command is safe to re-run.

Common's ``filetype:video`` search was used to find candidates; the titles
below are pinned so the set is reproducible instead of "whatever search
returned today".
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, ".e2e", "rw", "media")
API = "https://commons.wikimedia.org/w/api.php"
UA = "NoClipValidation/1.0 (local reframing validation)"
MAX_SECONDS = 45
MAX_WIDTH = 1280

#: category -> Commons file title. Categories follow the validation mandate.
SET = [
    ("two_person", "File:RNC debate video (partial).webm"),
    ("group_crowd", "File:Market in Nouadhibou.webm"),
    ("cartoon", "File:Lacets - Trailer - Children's Animation Series.webm"),
    ("gameplay", "File:Dishonored 2 gameplay clip.webm"),
    ("wide_establishing", "File:Ober Mountain aerial tramway - October 2023 - Sarah Stierch.webm"),
    ("moving_subject", "File:Traffic on Slovenska street 2.webm"),
    ("no_face", "File:Traffic on a cobbled street - soundscape.webm"),
]


def _api(params):
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def _info(title):
    """Return (download_url, width, height, duration, author, licence, page)."""
    data = _api({
        "action": "query", "format": "json", "titles": title,
        "prop": "videoinfo",
        "viprop": "url|size|derivatives|extmetadata",
    })
    pages = (data.get("query") or {}).get("pages") or {}
    page = next(iter(pages.values()), {})
    if "missing" in page:
        raise SystemExit("not on Commons: " + title)
    info = (page.get("videoinfo") or [{}])[0]
    meta = info.get("extmetadata") or {}
    url = info.get("url") or ""
    # Prefer a 480p/720p transcode when the original is large: it is the same
    # footage, just cheaper to move around, and 480p is plenty for composition.
    if (info.get("size") or 0) > 40e6:
        for derivative in info.get("derivatives") or []:
            src = derivative.get("src") or ""
            if derivative.get("type", "").startswith("video/webm") and (
                    "480p" in src or "720p" in src):
                url = src
                break
    return {
        "url": url,
        "width": info.get("width"),
        "height": info.get("height"),
        "duration": info.get("duration"),
        "author": (meta.get("Artist") or {}).get("value", ""),
        "license": (meta.get("LicenseShortName") or {}).get("value", ""),
        "page": "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
    }


def _download(url, dest, attempts=6):
    """Fetch ``url`` to ``dest``, backing off when Commons rate-limits."""
    import time
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp, \
                    open(dest, "wb") as handle:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    handle.write(chunk)
            time.sleep(3)  # upload.wikimedia.org throttles bursts
            return
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == attempts - 1:
                raise
            wait = 15 * (attempt + 1)
            print("    rate limited, retrying in %ds" % wait, flush=True)
            time.sleep(wait)


def _normalise(src, dest):
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-i", src, "-t", str(MAX_SECONDS),
        "-vf", "scale='min(%d,iw)':-2" % MAX_WIDTH,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", dest,
    ], check=True)


def main():
    listing = "--list" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    manifest = []
    for category, title in SET:
        target = os.path.join(OUT, category + ".mp4")
        info = _info(title)
        entry = {"category": category, "title": title, **info,
                 "file": os.path.relpath(target, ROOT)}
        manifest.append(entry)
        print("%-18s %-52s %ss %sx%s %s" % (
            category, title[5:53], round(info["duration"] or 0),
            info["width"], info["height"], info["license"]), flush=True)
        if listing:
            continue
        if os.path.isfile(target):
            print("    already present", flush=True)
            continue
        raw = target + ".download"
        print("    fetching", info["url"], flush=True)
        _download(info["url"], raw)
        _normalise(raw, target)
        os.remove(raw)
    if not listing:
        with open(os.path.join(ROOT, ".e2e", "rw", "manifest.json"),
                  "w", encoding="utf-8") as handle:
            json.dump({"max_seconds": MAX_SECONDS, "items": manifest},
                      handle, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
