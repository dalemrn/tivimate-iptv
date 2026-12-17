"""Write the small GitHub Pages landing page."""
from __future__ import annotations

import json
import os
import sys
from collections import Counter

from common import DATA, PUBLIC

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TiviMate IPTV playlist</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ font-family: system-ui, sans-serif; max-width: 44rem; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.55; }}
  code, a {{ color: #7cc4ff; }}
  pre {{ background: #1b1f24; padding: 1rem; border-radius: 8px; overflow-x: auto; }}
  table {{ border-collapse: collapse; }}
  td, th {{ text-align: left; padding: 0.2rem 1rem 0.2rem 0; }}
</style>
</head>
<body>
<h1>TiviMate IPTV</h1>
<p>Curated playlist and matching XMLTV guide, rebuilt nightly.</p>
<ul>
  <li><a href="playlist.m3u">playlist.m3u</a> &mdash; {count} channels in {groups} groups</li>
  <li><a href="epg.xml">epg.xml</a> &mdash; {programmes} programmes ({size:.1f} MiB)</li>
  <li><a href="epg.xml.gz">epg.xml.gz</a> &mdash; compressed guide</li>
</ul>

<h2>Add to TiviMate</h2>
<pre>Playlist URL: {playlist_url}
EPG URL:      {epg_url}</pre>

<h2>Video on Demand (optional)</h2>
<p>TiviMate's native Movies and Series tabs require an Xtream Codes source. For
public-domain films and TV from the Internet Archive, add Archive Watch as a
separate Xtream Codes playlist (public, no signup):</p>
<pre>Server:   https://archivewatch-pulse.benwilkoff.workers.dev
Username: archivewatch
Password: archivewatch</pre>
<p>Alternatively, add its combined VOD/live M3U as a second playlist:
<a href="https://archivewatch.org/feeds/archivewatch.m3u">archivewatch.org/feeds/archivewatch.m3u</a>
(flat list rather than TiviMate's Movies/Series tabs). VOD is separate from the
live playlist and EPG above. The live playlist contains no radio or audio-only
streams.</p>

<h2>Groups</h2>
<table>
<tr><th>Group</th><th>Channels</th></tr>
{rows}
</table>
</body>
</html>
"""


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))
    counts = Counter(item["group"] for item in lineup)

    programmes = 0
    size = 0.0
    epg_path = PUBLIC / "epg.xml"
    if epg_path.exists():
        text = epg_path.read_text("utf-8")
        programmes = text.count("<programme ")
        size = epg_path.stat().st_size / 1024 / 1024

    rows = "\n".join(
        f"<tr><td>{group}</td><td>{n}</td></tr>" for group, n in counts.items()
    )
    base = os.environ.get("PAGES_URL", "").strip().rstrip("/")
    if not base:
        base = "https://<your-user>.github.io/tivimate-iptv"
    html = PAGE.format(
        count=len(lineup),
        groups=len(counts),
        programmes=programmes,
        size=size,
        rows=rows,
        playlist_url=base + "/playlist.m3u",
        epg_url=base + "/epg.xml.gz",
    )
    out = PUBLIC / "index.html"
    out.write_text(html, "utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
