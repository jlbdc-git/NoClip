#!/usr/bin/env python3
"""Resolve the exact package closure the engine needs, for tools/package.ps1.

Hand-maintained allow-lists kept losing transitive imports (huggingface_hub's
HTTP stack, then truststore), and the failure only showed up when the packaged
app tried to load a Whisper model. This walks PyPI metadata from the engine's
real roots instead:

    roots -> Requires-Dist (no extras) -> ... -> every reachable distribution

and prints the top-level entries those distributions install into
site-packages, which the packager copies verbatim.

Run with the SOURCE venv interpreter; output is JSON on stdout.
"""
from __future__ import annotations

import json
import sys
from importlib.metadata import PackageNotFoundError, distribution

# What the engine imports directly. Everything else is pulled in transitively.
ROOTS = (
    "psutil",
    "faster-whisper",
    "ctranslate2",
    "av",
    "numpy",
    "opencv-python",
    "onnxruntime",
    "pyyaml",
    "requests",
    "huggingface-hub",
    "tokenizers",
    "diskcache",
    "jinja2",
    # Optional offline LLM stack: copied when present, never required.
    "llama-cpp-python",
)

SKIP = {
    # Build-time / packaging tools: never imported by the engine at runtime.
    "pip", "setuptools", "wheel", "packaging", "pkg-resources",
}


def _requirement_name(raw: str) -> str | None:
    text = raw.split(";")[0].strip()
    if not text:
        return None
    for separator in ("===", "==", ">=", "<=", "~=", "!=", ">", "<", " "):
        text = text.split(separator)[0]
    text = text.split("[")[0].strip()
    return text or None


def main() -> int:
    seen: dict[str, object] = {}
    missing: list[str] = []
    queue = list(ROOTS)
    while queue:
        name = queue.pop()
        key = name.lower()
        if not key or key in seen or key in SKIP:
            continue
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            # Only a problem for the hard roots; optional ones may be absent.
            if key in {r.lower() for r in ROOTS} and key != "llama-cpp-python":
                missing.append(name)
            continue
        seen[key] = dist
        for requirement in dist.requires or []:
            if "extra ==" in requirement:
                continue
            child = _requirement_name(requirement)
            if child:
                queue.append(child)

    # Console scripts, stale bytecode and build metadata are never imported.
    ignored_top_level = {"__pycache__", "bin", "Scripts", "..", ""}
    top_level: set[str] = set()
    for dist in seen.values():
        for entry in dist.files or []:
            parts = str(entry).replace("\\", "/").split("/")
            if parts and parts[0] not in ignored_top_level:
                top_level.add(parts[0])

    print(json.dumps({
        "distributions": sorted(seen),
        "top_level": sorted(top_level),
        "missing": sorted(missing),
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
