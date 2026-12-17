"""Download every upstream source into .cache/ (reused while fresh)."""
from __future__ import annotations

import sys

from common import CACHE, fetch

API = "https://iptv-org.github.io/api/"
REPO = "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/"
MJH = "https://i.mjh.nz/"

SOURCES: dict[str, str] = {
    # iptv-org API
    "channels.json": API + "channels.json",
    "streams.json": API + "streams.json",
    "guides.json": API + "guides.json",
    "blocklist.json": API + "blocklist.json",
    # base playlists
    "eng.m3u": "https://iptv-org.github.io/iptv/languages/eng.m3u",
    "us.m3u": "https://iptv-org.github.io/iptv/countries/us.m3u",
    "uk.m3u": "https://iptv-org.github.io/iptv/countries/uk.m3u",
    "ca.m3u": "https://iptv-org.github.io/iptv/countries/ca.m3u",
    "au.m3u": "https://iptv-org.github.io/iptv/countries/au.m3u",
    "ie.m3u": "https://iptv-org.github.io/iptv/countries/ie.m3u",
    "nz.m3u": "https://iptv-org.github.io/iptv/countries/nz.m3u",
    # per-service playlists
    "us_pluto.m3u": REPO + "us_pluto.m3u",
    "us_samsung.m3u": REPO + "us_samsung.m3u",
    "us_roku.m3u": REPO + "us_roku.m3u",
    "us_plex.m3u": REPO + "us_plex.m3u",
    "us_pbs.m3u": REPO + "us_pbs.m3u",
    "us_local.m3u": REPO + "us_local.m3u",
    "us_xumo.m3u": REPO + "us_xumo.m3u",
    "us_tubi.m3u": REPO + "us_tubi.m3u",
    "us_stirr.m3u": REPO + "us_stirr.m3u",
    "us_vizio.m3u": REPO + "us_vizio.m3u",
    "us_firetv.m3u": REPO + "us_firetv.m3u",
    "us_amagi.m3u": REPO + "us_amagi.m3u",
    "us_frequency.m3u": REPO + "us_frequency.m3u",
    "us_sofast.m3u": REPO + "us_sofast.m3u",
    "us_distro.m3u": REPO + "us_distro.m3u",
    "us_tcl.m3u": REPO + "us_tcl.m3u",
    "us_cbsn.m3u": REPO + "us_cbsn.m3u",
    "uk_pluto.m3u": REPO + "uk_pluto.m3u",
    "uk_samsung.m3u": REPO + "uk_samsung.m3u",
    "uk_rakuten.m3u": REPO + "uk_rakuten.m3u",
    "uk_bbc.m3u": REPO + "uk_bbc.m3u",
    "ca_pluto.m3u": REPO + "ca_pluto.m3u",
    "ca_samsung.m3u": REPO + "ca_samsung.m3u",
    "ca_stingray.m3u": REPO + "ca_stingray.m3u",
    "au_samsung.m3u": REPO + "au_samsung.m3u",
    "nz_samsung.m3u": REPO + "nz_samsung.m3u",
    "ie_samsung.m3u": REPO + "ie_samsung.m3u",
    # extra sources
    "localnow.m3u": "https://www.apsattv.com/localnow.m3u",
    "freetv.m3u": "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8",
    "mjh_all.m3u": MJH + "all/raw-tv.m3u8",
    # MJH channel metadata (FAST ids + names for EPG matching)
    "mjh_pluto.json": MJH + "PlutoTV/.channels.json",
    "mjh_samsung.json": MJH + "SamsungTVPlus/.channels.json",
    "mjh_plex.json": MJH + "Plex/.channels.json",
    "mjh_roku.json": MJH + "Roku/.channels.json",
}


def main() -> int:
    ok = failed = 0
    for name, url in SOURCES.items():
        try:
            body = fetch(url, name)
            print(f"  ok   {name:20s} {len(body) / 1024:9.0f} KiB")
            ok += 1
        except Exception as exc:  # noqa: BLE001 - report and continue
            print(f"  FAIL {name:20s} {exc}")
            failed += 1
    print(f"\n{ok} fetched, {failed} failed -> {CACHE}")
    # Optional per-service playlists come and go; only fail if a core source is missing.
    core = ("channels.json", "streams.json", "guides.json", "blocklist.json", "eng.m3u")
    missing_core = [n for n in core if not (CACHE / n).exists()]
    return 1 if missing_core else 0


if __name__ == "__main__":
    sys.exit(main())
