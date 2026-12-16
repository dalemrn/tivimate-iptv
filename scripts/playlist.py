"""Write public/playlist.m3u from the resolved lineup."""
from __future__ import annotations

import json
import os
import sys

from common import DATA, PUBLIC, format_display_name


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))

    header = "#EXTM3U"
    epg_url = os.environ.get("EPG_URL", "").strip()
    if epg_url:
        header += f' x-tvg-url="{epg_url}"'
    lines = [header]
    for item in lineup:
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
    print(f"wrote {out} ({len(lineup)} channels, {out.stat().st_size / 1024:.0f} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
