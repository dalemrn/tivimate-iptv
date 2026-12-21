"""Write public/playlist.m3u from the resolved lineup, grouped by country within each group."""
from __future__ import annotations

import json
import os
import sys

from common import DATA, PUBLIC, format_display_name, is_radio_entry


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))

    # Sorting: within each group, US first, then UK, then CA, AU, IE, NZ, then others
    country_rank = {"us": 0, "uk": 1, "ca": 2, "au": 3, "ie": 4, "nz": 5}

    # Popular channels that should appear first within each group (case-insensitive prefix match)
    popular = {
        "Sports": ["ESPN", "ESPN2", "ESPNU", "ESPN8: The Ocho", "Fox Sports 1", "Fox Sports 2",
                    "Fubo Sports Network", "NBC Sports NOW", "NFL Network", "NHL Network",
                    "Pickleball TV", "SEC Network", "SPEEDVISION", "SportsGrid", "Stadium",
                    "Tennis Channel", "T2", "Big Ten Network", "Willow Sports", "FIFA+", "Game+",
                    "TSN The Ocho", "UniMas", "TUDN"],
    }

    def sort_key(item):
        group = item.get("group", "")
        country = item.get("country", "")
        rank = country_rank.get(country.lower(), 6)  # default 6 for others
        name = item.get("name", "").lower()
        # popularity index within group: earlier index = higher priority; unmatched get len(popular)
        if group in popular:
            pop_index = len(popular[group])
            for i, p in enumerate(popular[group]):
                if name.startswith(p.lower()):
                    pop_index = i
                    break
        else:
            pop_index = len(popular.get(group, []))
        return (group, rank, pop_index, name)

    lineup.sort(key=sort_key)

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
