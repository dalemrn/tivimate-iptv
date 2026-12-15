"""End-to-end build: fetch sources, index, resolve, playlist, EPG."""
from __future__ import annotations

import argparse
import sys

import epg
import fetch
import index
import playlist
import probe
import resolve
import landing


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-fetch", action="store_true", help="use cached upstream data")
    parser.add_argument("--no-epg", action="store_true", help="skip the EPG build")
    args = parser.parse_args()

    steps = []
    if not args.no_fetch:
        steps.append(("fetch", fetch.main))
    steps += [
        ("index", index.main),
        ("resolve", resolve.main),
        ("probe", probe.main),
        ("playlist", playlist.main),
    ]
    if not args.no_epg:
        steps.append(("epg", epg.main))
    steps.append(("site", landing.main))

    for name, fn in steps:
        print(f"\n=== {name} ===", flush=True)
        code = fn() or 0
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
