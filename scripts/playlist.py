"""Write public/playlist.m3u from the resolved lineup, alphabetized within groups."""
from __future__ import annotations

import json
import os
import sys

from common import DATA, PUBLIC, format_display_name, is_radio_entry


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))

    # Sort all items alphabetically by name
    lineup = sorted(lineup, key=lambda x: x.get("name", "").lower())

    header = "#EXTM3U"
    epg_url = os.environ.get("EPG_URL", "").strip()
    if epg_url:
        header += f' x-tvg-url="{epg_url}"'
    lines = [header]
    skipped_radio = 0
    for item in lineup:
        if is_radio_entry(item.get("name", ""), item.get("url", "")):
            skipped_radio += 1
            continue
        attrs = [f'tvg-id="{item["tvg_id"]}"']
        if item.get("logo"):
            attrs.append(f'tvg-logo="{item["logo"]}"')
        attrs.append(f'group-title="{item["group"]}"')
        display = item.get("display_name") or format_display_name(
            item["name"], item.get("country") or "us", item.get("geo", False)
        )
        lines.append(f'#EXTINF:-1 {" ".join(attrs)},{display}')
        lines.append(item["url"])

    out = PUBLIC / "playlist.m3u"
    out.write_text("\n".join(lines) + "\n", "utf-8")
    written = len(lineup) - skipped_radio
    print(f"wrote {out} ({written} channels, {out.stat().st_size / 1024:.0f} KiB)")
    if skipped_radio:
        print(f"skipped {skipped_radio} radio/audio-only entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
