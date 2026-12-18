"""Fail the build when the generated EPG is missing coverage for any channel."""
from __future__ import annotations

import datetime as dt
import json
import sys
import xml.etree.ElementTree as ET

from common import DATA, PUBLIC


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))
    epg_path = PUBLIC / "epg.xml"
    if not epg_path.exists():
        print(f"ERROR: missing {epg_path}")
        return 1

    root = ET.parse(epg_path).getroot()
    channels = {ch.get("id") for ch in root.findall("channel")}
    now = dt.datetime.now(dt.timezone.utc)

    def parse_ts(value: str) -> dt.datetime | None:
        value = value.strip()
        try:
            return dt.datetime.strptime(value, "%Y%m%d%H%M%S %z")
        except ValueError:
            try:
                return dt.datetime.strptime(value[:14], "%Y%m%d%H%M%S").replace(
                    tzinfo=dt.timezone.utc
                )
            except ValueError:
                return None

    with_programmes: set[str] = set()
    with_current: set[str] = set()
    for prog in root.findall("programme"):
        if not prog.findtext("title"):
            continue
        channel = prog.get("channel", "")
        with_programmes.add(channel)
        start = parse_ts(prog.get("start", ""))
        stop = parse_ts(prog.get("stop", ""))
        if start and stop and start <= now < stop:
            with_current.add(channel)

    missing_channel = [item["name"] for item in lineup if item["tvg_id"] not in channels]
    missing_programme = [
        item["name"] for item in lineup if item["tvg_id"] not in with_programmes
    ]
    missing_current = [
        item["name"] for item in lineup if item["tvg_id"] not in with_current
    ]
    broken = set(missing_channel) | set(missing_programme) | set(missing_current)
    covered = len(lineup) - len(broken)
    pct = covered / len(lineup) * 100 if lineup else 100.0
    print(f"EPG coverage: {covered}/{len(lineup)} ({pct:.1f}%)")
    if missing_channel:
        print("Missing channel elements: " + ", ".join(missing_channel))
    if missing_programme:
        print("Channels without programmes: " + ", ".join(missing_programme))
    if missing_current:
        print("Channels without a current programme: " + ", ".join(missing_current))
    if covered != len(lineup):
        print("ERROR: EPG coverage must be 100%")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
