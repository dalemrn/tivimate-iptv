"""Turn config/lineup.yml into a resolved channel list (data/lineup.json)."""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict

from common import CACHE, CONFIG, DATA, UA, is_radio_entry, read_yaml, write_json

# Guide sites we trust, most preferred first, per country.
SITE_PREF = {
    "us": ["tvguide.com", "ontvtonight.com", "tvpassport.com",
           "epg.iptvx.one", "gatotv.com", "distro.tv", "beinsports.com",
           "tcm.com", "ionplustv.com"],
    "uk": ["freeview.co.uk", "sky.com", "mytelly.co.uk", "entertainment.ie",
           "tv24.co.uk", "tvireland.ie"],
    "ca": ["ontvtonight.com", "tvguide.com", "tvpassport.com", "tvhebdo.com"],
    "au": ["foxtel.com.au", "ontvtonight.com"],
    "ie": ["sky.com", "entertainment.ie", "mytelly.co.uk", "tvireland.ie"],
    "nz": ["nzxmltv.com", "sky.co.nz"],
}

MJH_PATH = {"pluto": "PlutoTV/us", "samsung": "SamsungTVPlus/us", "roku": "Roku/all", "all": "all"}


PLUTO_COUNTRY_IPS = {
    "US": "73.15.11.1",
    "CA": "192.206.151.131",
    "GB": "81.2.69.142",
}


def pluto_roku_url(channel_id: str, country: str = "US") -> str:
    """Resolve a Pluto channel to a fresh muxed Roku HLS master URL.

    Pluto's web profile serves separate audio/video renditions, which can
    stall in players when SSAI ad breaks switch clips and key methods. The
    Roku profile is muxed (single TS rendition) and more tolerant. Tokens are
    short-lived, so the playlist build refreshes this URL on every run.
    """
    country = country.upper()
    if country not in PLUTO_COUNTRY_IPS:
        raise ValueError(f"unsupported Pluto Roku country: {country}")
    client_id = str(uuid.uuid4())
    params = {
        "appName": "rokuchannel",
        "appVersion": "1.0",
        "deviceVersion": "1.0",
        "deviceModel": "web",
        "deviceMake": "rokuChannel",
        "deviceType": "rokuchannel",
        "embedPartner": "rokuchannel",
        "clientModelNumber": "1.0.0",
        "clientID": client_id,
        "channelId": channel_id,
        "serverSideAds": "false",
        "country": country,
        "language": "en",
    }
    last_exc: Exception | None = None
    data = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                "https://boot.pluto.tv/v4/start?" + urllib.parse.urlencode(params),
                headers={"User-Agent": UA, "X-Forwarded-For": PLUTO_COUNTRY_IPS[country]},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.load(resp)
            break
        except Exception as exc:  # noqa: BLE001 - retry transient token errors
            last_exc = exc
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
    if data is None:
        raise RuntimeError(f"Pluto token request failed: {last_exc}") from last_exc
    params = {
        "jwt": data["sessionToken"],
        "includeExtendedEvents": "true",
        "masterJWTPassthrough": "true",
    }
    server = data["servers"]["stitcher"].rstrip("/")
    return (
        f"{server}/v2/stitch/hls/channel/{channel_id}/master.m3u8?"
        + urllib.parse.urlencode(params)
    )


def pluto_ca_roku_url(channel_id: str) -> str:
    """Backward-compatible helper for Canada-only Pluto channels."""
    return pluto_roku_url(channel_id, "CA")


def resolve_custom_url(url: str, fallback: str) -> str:
    if url.startswith("pluto-roku://"):
        target = url.split("://", 1)[1]
        country, sep, channel_id = target.partition("/")
        if not sep:
            country, channel_id = "US", target
        try:
            return pluto_roku_url(channel_id, country)
        except Exception as exc:  # noqa: BLE001 - keep the indexed fallback
            if fallback.startswith(("pluto-roku://", "pluto-ca-roku://")) or not fallback:
                raise RuntimeError(
                    f"Pluto Roku token refresh failed for {channel_id} and no "
                    f"resolved fallback is available: {exc}"
                ) from exc
            print(f"warning: Pluto Roku token refresh failed ({exc}); using indexed feed", file=sys.stderr)
            return fallback
    if url.startswith("pluto-ca-roku://"):
        channel_id = url.split("://", 1)[1]
        try:
            return pluto_roku_url(channel_id, "CA")
        except Exception as exc:  # noqa: BLE001 - keep the indexed fallback
            if fallback.startswith(("pluto-roku://", "pluto-ca-roku://")) or not fallback:
                raise RuntimeError(
                    f"Pluto Roku token refresh failed for {channel_id} and no "
                    f"resolved fallback is available: {exc}"
                ) from exc
            print(f"warning: Pluto Roku token refresh failed ({exc}); using indexed feed", file=sys.stderr)
            return fallback
    return url


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s or "channel"


def quality(entry: dict) -> int:
    q = entry.get("quality") or ""
    return int(q[:-1]) if q[:-1].isdigit() else 0


def rank(entry: dict):
    return (
        not entry["epg_sites"],      # a guide source is the strongest signal
        entry["needs_headers"],      # TiviMate cannot send per-channel headers
        entry.get("fast", False),    # prefer the broadcaster's own feed
        entry["not24"],
        -quality(entry),
    )


def build_guide_index(guides: list[dict]):
    """base channel id -> site -> list of site ids (deduped, feed first)."""
    index: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for g in guides:
        channel = g.get("channel")
        if not channel:
            continue
        index[channel.split("@", 1)[0]][g["site"]].append(g)
    return index


def guide_candidates(entry: dict, guide_index, country: str) -> list[str]:
    """Ordered guide refs for a channel: preferred site first, then fallbacks."""
    by_site = guide_index.get(entry["base"])
    if not by_site:
        return []
    feed = entry["id"].split("@", 1)[1] if "@" in entry["id"] else ""
    prefs = SITE_PREF.get(country, SITE_PREF["us"])
    order = [s for s in prefs if s in by_site] + [s for s in by_site if s not in prefs]
    refs: list[str] = []
    for site in order:
        candidates = by_site[site]
        # Prefer the guide row for the same feed, else the first one.
        chosen = [g for g in candidates if feed and (g.get("feed") or "") == feed]
        for row in chosen or candidates[:1]:
            if site == "i.mjh.nz":
                # MJH site ids are "<path>#<id>", which we can fetch directly.
                ref = f"mjh:{row['site_id']}"
            else:
                ref = f"{site}:{row['site_id']}"
            if ref not in refs:
                refs.append(ref)
    return refs


def main() -> int:
    index = json.loads((DATA / "index.json").read_text("utf-8"))
    guides = json.loads((CACHE / "guides.json").read_text("utf-8"))
    lineup = read_yaml(CONFIG / "lineup.yml")["groups"]

    guide_index = build_guide_index(guides)
    by_base: dict[str, list[dict]] = defaultdict(list)
    for entry in index:
        by_base[entry["base"]].append(entry)

    out: list[dict] = []
    missing: list[str] = []
    no_guide: list[str] = []
    seen_ids: dict[str, str] = {}

    for group, items in lineup.items():
        for item in items:
            name = item["name"]
            base = item["id"]
            cands = by_base.get(base, [])
            if item.get("stream"):
                pattern = re.compile(item["stream"], re.I)
                cands = [c for c in cands if pattern.search(c["raw_name"])]
            cands = [
                c
                for c in cands
                if not c["needs_headers"]
                and not is_radio_entry(
                    c.get("raw_name") or c.get("name", ""),
                    c.get("url", ""),
                    c.get("categories"),
                )
            ]
            if not cands and item.get("url"):
                # Curated entries can point directly at a verified stream even
                # when the channel has no indexed upstream candidate.
                cc = base.rsplit(".", 1)[-1].lower() if "." in base else "us"
                if cc not in SITE_PREF:
                    cc = "us"
                cands = [
                    {
                        "source": "custom",
                        "fast": False,
                        "id": base,
                        "base": base,
                        "name": name,
                        "raw_name": name,
                        "url": item["url"],
                        "logo": item.get("logo", ""),
                        "country": cc,
                        "quality": item.get("quality", ""),
                        "labels": [],
                        "geo": bool(item.get("geo", False)),
                        "not24": False,
                        "needs_headers": False,
                        "epg_sites": sorted(guide_index.get(base, {})),
                        "categories": [],
                        "mjh_id": None,
                        "mjh_svc": None,
                    }
                ]
            if not cands:
                missing.append(f"{group}: {name} ({base})")
                continue
            ranked = sorted(cands, key=rank)
            chosen = ranked[0]
            if item.get("url"):
                custom = dict(chosen)
                pluto_fallback = next(
                    (
                        c["url"]
                        for c in ranked
                        if not c["url"].startswith(("pluto-roku://", "pluto-ca-roku://"))
                    ),
                    "",
                )
                try:
                    custom_url = resolve_custom_url(item["url"], pluto_fallback)
                except RuntimeError as exc:
                    print(f"warning: skipping {name}: {exc}", file=sys.stderr)
                    missing.append(f"{group}: {name} ({base})")
                    continue
                if custom_url.startswith(("pluto-roku://", "pluto-ca-roku://")):
                    print(f"warning: skipping {name}: unresolved Pluto scheme", file=sys.stderr)
                    missing.append(f"{group}: {name} ({base})")
                    continue
                custom.update(
                    url=custom_url,
                    source="custom",
                    quality=item.get("quality", chosen.get("quality", "")),
                )
                if "logo" in item:
                    custom["logo"] = item["logo"]
                # A custom URL must not inherit the old anchor stream's
                # geo label; the probe will mark it if it fails geo-like.
                custom["geo"] = bool(item["geo"]) if "geo" in item else False
                if item.get("fallback") is False:
                    # Explicitly pinned feed: never substitute another stream
                    # (for example a signed-language variant of a channel).
                    ranked = [custom]
                else:
                    ranked = [custom] + [
                        c for c in ranked if c["url"] != custom["url"]
                    ]
                chosen = custom
            elif "geo" in item:
                pinned = dict(chosen)
                pinned["geo"] = bool(item["geo"])
                ranked = [pinned] + [c for c in ranked if c["url"] != pinned["url"]]
                chosen = pinned

            country = chosen["country"] or "us"
            alts: list[str] = []
            if item.get("guide"):
                alts.append(item["guide"])
            if chosen.get("mjh_svc") and chosen.get("mjh_id"):
                alts.append(f"mjh:{MJH_PATH[chosen['mjh_svc']]}#{chosen['mjh_id']}")
            for ref in guide_candidates(chosen, guide_index, country):
                if ref not in alts:
                    alts.append(ref)
            fallbacks = item.get("guide_fallback") or []
            if isinstance(fallbacks, str):
                fallbacks = [fallbacks]
            for ref in fallbacks:
                if ref not in alts:
                    alts.append(ref)
            guide = alts[0] if alts else None
            if not guide:
                no_guide.append(f"{group}: {name} ({base})")

            tvg_id = item.get("tvg_id") or slug(name)
            if tvg_id in seen_ids:
                tvg_id = f"{tvg_id}-{slug(base)}"
            seen_ids[tvg_id] = name

            logo = item.get("logo") or chosen.get("logo") or next(
                (c.get("logo", "") for c in ranked if c.get("logo")), ""
            )
            out.append(
                {
                    "group": group,
                    "name": name,
                    "tvg_id": tvg_id,
                    "url": chosen["url"],
                    "logo": logo,
                    "source": chosen["source"],
                    "source_id": chosen["id"],
                    "country": country,
                    "quality": chosen["quality"],
                    "geo": chosen["geo"],
                    "geo_pinned": "geo" in item,
                    "guide": guide,
                    "guide_alts": alts,
                    "candidates": [
                        {
                            "url": c["url"],
                            "source": c["source"],
                            "source_id": c["id"],
                            "quality": c["quality"],
                            "geo": c["geo"],
                            "logo": c["logo"],
                        }
                        for c in ranked[:6]
                    ],
                }
            )

    write_json(DATA / "lineup.json", out)

    print(f"resolved {len(out)} channels in {len(lineup)} groups")
    for group, items in lineup.items():
        n = sum(1 for e in out if e["group"] == group)
        print(f"  {group:15s} {n:3d} / {len(items)}")
    with_guide = sum(1 for e in out if e["guide"])
    print(f"guide coverage: {with_guide}/{len(out)} ({with_guide / len(out):.1%})")

    if missing:
        print(f"\nMISSING ({len(missing)}):")
        for line in missing:
            print("  " + line)
    if no_guide:
        print(f"\nNO GUIDE ({len(no_guide)}):")
        for line in no_guide:
            print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
