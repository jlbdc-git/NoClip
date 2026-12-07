#!/usr/bin/env python3
"""Live provider check (NOT part of the offline test suite).

Usage:
    python engine/research_live_check.py "quantum computing"
    python engine/research_live_check.py "topic" --provider exa

This contacts a real provider through the production network guard and prints
what actually came back. It never prints credentials. Exa is skipped when no
DPAPI key is stored (see Settings -> Research providers).

Exit codes: 0 = the requested provider answered with at least one normalized
result; 2 = no provider was available; 1 = the provider call failed.
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from services.research_providers import ProviderError, ProviderRegistry  # noqa: E402
from services.research_secrets import ResearchSecrets  # noqa: E402
from services.settings_service import SettingsService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--provider", default="wikipedia")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()

    settings = SettingsService()
    registry = ProviderRegistry(ResearchSecrets(settings))
    try:
        provider = registry.get(args.provider)
    except ProviderError as exc:
        print(f"BLOCKED: {exc}")
        return 2
    if not provider.configured():
        print(f"BLOCKED: {provider.label} is not configured "
              f"(no API key stored).")
        return 2

    print(f"Provider: {provider.label}")
    try:
        rows = provider.search(args.query, "web_search", args.limit)
    except ProviderError as exc:
        print(f"FAILED [{exc.kind}]: {exc}")
        return 1
    print(f"Results: {len(rows)}")
    for row in rows:
        print(f"- {row['title']}")
        print(f"  url: {row['url']}")
        print(f"  publisher: {row['publisher']}  published: "
              f"{row['published_at'] or '(unavailable)'}")
        print(f"  retrieved: {row['retrieved_at']}")
        print(f"  snippet: {(row['description'] or '')[:120]}")
    if not rows:
        print("FAILED: provider returned zero results")
        return 1

    first = rows[0]
    # Providers enforce a 1 request/second floor; respect it instead of
    # retrying into a local rate-limit refusal.
    import time
    time.sleep(1.05)
    try:
        page = provider.retrieve(first["url"])
    except ProviderError as exc:
        print(f"Retrieval failed [{exc.kind}]: {exc}")
        return 1
    print(f"Retrieved: {page.get('title')}")
    print(f"  rights: {page.get('rights_status')} — {page.get('rights_basis')}")
    print(f"  text: {(page.get('text') or '')[:160]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
