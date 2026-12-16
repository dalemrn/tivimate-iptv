"""Build a normalised channel index from every fetched source."""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict

from common import (
    CACHE,
    DATA,
    base_id,
    clean_name,
    country_of,
    load_json,
    norm_name,
    parse_m3u,
    quality_of,
    write_json,
)

REGIONS = {"us", "uk", "ca", "au", "ie", "nz"}
FAST_SRCS = {"pluto", "samsung", "roku", "plex", "xumo", "tubi"}
PLUTO_RE = re.compile(r"plu-([a-f0-9]{24})")
UA_LIKE = re.compile(r"Mozilla|Safari|Chrome/\d|Gecko", re.I)

# us_pbs.m3u names are stable enough to key on; each stream gets a stable
# id so TiviMate can match it against the guide we generate.
PBS_IDS = {
    "PBS National East": "PBS.East.us",
    "PBS National West": "PBS.West.us",
    "PBS Kids Eastern/Central": "PBSKids.East.us",
    "PBS Kids Mountain": "PBSKids.Mountain.us",
    "PBS Kids Pacific": "PBSKids.Pacific.us",
    "PBS Kids Alaska": "PBSKids.Alaska.us",
    "Arkansas PBS": "PBS.KETS.us",
    "PBS Honolulu HI (KHET)": "PBS.KHET.us",
    "PBS Lincoln NE (KUON)": "PBS.KUON.us",
    "PBS Sedalia British Columbia MO (KMOS)": "PBS.KMOS.us",
    "PBS New Jersey NJ (WNJT)": "PBS.WNJT.us",
    "PBS MPT Baltimore MD (WMPB)": "PBS.WMPB.us",
    "WMPT-DT2 (PBS Create)": "PBS.Create.us",
}


def pbs_id(entry: dict) -> str:
    name = clean_name(entry.get("name", ""))
    if name in PBS_IDS:
        return PBS_IDS[name]
    return "PBS." + re.sub(r"[^A-Za-z0-9]+", "", name)[:24] + ".us"


def mjh_channels(doc: dict) -> dict:
    """MJH channel maps come in two shapes: top-level or regions.<cc>.channels."""
    if isinstance(doc.get("channels"), dict):
        return doc["channels"]
    regions = doc.get("regions") or {}
    out: dict = {}
    for cc, region in regions.items():
        chans = (region or {}).get("channels")
        if isinstance(chans, dict):
            for cid, info in chans.items():
                out.setdefault(cid, {**info, "_region": cc})
    return out


def main() -> int:
    channels = {c["id"]: c for c in load_json("channels.json")}
    blocklist = {b["channel"]: b["reason"] for b in load_json("blocklist.json")}
    guides = load_json("guides.json")

    streams_by_url: dict[str, dict] = {}
    streams_by_channel: dict[str, list] = defaultdict(list)
    for s in load_json("streams.json"):
        streams_by_url[s["url"]] = s
        if s.get("channel"):
            streams_by_channel[base_id(s["channel"])].append(s)

    guide_sites: dict[str, set] = defaultdict(set)
    for g in guides:
        if g.get("channel") and g.get("site"):
            guide_sites[base_id(g["channel"])].add(g["site"])

    mjh = {
        "pluto": mjh_channels(load_json("mjh_pluto.json")),
        "samsung": mjh_channels(load_json("mjh_samsung.json")),
        "roku": mjh_channels(load_json("mjh_roku.json")),
    }
    mjh_by_norm = {
        svc: {norm_name(info.get("name", "")): cid for cid, info in chans.items()}
        for svc, chans in mjh.items()
    }

    entries: list[dict] = []
    by_key: dict[tuple[str, str], dict] = {}

    def add(src: str, e: dict, *, force_id: str | None = None) -> None:
        url = e.get("url", "")
        if not url:
            return
        raw_id = force_id or e.get("tvg_id", "")
        cid = base_id(raw_id)
        name = clean_name(e.get("name", ""))
        meta = channels.get(cid, {})
        if not name or UA_LIKE.search(e.get("name", "")):
            name = meta.get("name", "") or name

        # Resolve the FAST guide id before de-duplicating so channels that also
        # appear in the English playlist still pick up their MJH mapping.
        mjh_id = None
        mjh_svc = None
        m = PLUTO_RE.search(url)
        if m:
            mjh_id, mjh_svc = m.group(1), "pluto"
        elif src == "samsung":
            mjh_id = mjh_by_norm["samsung"].get(norm_name(name))
            mjh_svc = "samsung" if mjh_id else None
        elif src == "roku" or "roku" in url.lower():
            mjh_id = mjh_by_norm["roku"].get(norm_name(name))
            mjh_svc = "roku" if mjh_id else None

        key = (cid, url)
        if key in by_key:
            if mjh_id and not by_key[key]["mjh_id"]:
                by_key[key]["mjh_id"] = mjh_id
                by_key[key]["mjh_svc"] = mjh_svc
            return

        rec = streams_by_url.get(url)
        # Use only this URL's own upstream labels. Aggregating labels from every
        # feed of the channel falsely marked working streams as Geo-blocked.
        labels = set(rec.get("labels") or []) if rec else set()
        needs_headers = bool(rec and (rec.get("referrer") or rec.get("user_agent")))
        meta = channels.get(cid, {})
        country = country_of(cid) or meta.get("country", "").lower()
        if country not in REGIONS:
            country = ""

        mjh_id = None
        if src == "pluto":
            m = PLUTO_RE.search(url)
            mjh_id = m.group(1) if m else None
        elif src in ("samsung", "roku"):
            mjh_id = mjh_by_norm[src].get(norm_name(name))

        entry = {
            "source": src,
            "fast": src.split("_")[0] in FAST_SRCS,
            "id": raw_id or cid,
            "base": cid,
            "name": name,
            "raw_name": e.get("name", ""),
            "group_raw": e.get("group_raw", ""),
            "url": url,
            "logo": e.get("logo", ""),
            "country": country,
            "quality": quality_of(e.get("name", "")) or (rec or {}).get("quality", ""),
            "labels": sorted(labels),
            "geo": "Geo-blocked" in labels,
            "not24": "Not 24/7" in labels,
            "needs_headers": needs_headers,
            "closed": bool(meta.get("closed")),
            "replaced_by": meta.get("replaced_by"),
            "nsfw": bool(meta.get("is_nsfw")) or blocklist.get(cid) == "nsfw",
            "blocked": blocklist.get(cid),
            "epg_sites": sorted(guide_sites.get(cid, [])),
            "mjh_id": mjh_id,
            "mjh_svc": mjh_svc,
            "categories": meta.get("categories", []),
            "norm": norm_name(name),
        }
        entries.append(entry)
        by_key[key] = entry

    for e in parse_m3u((CACHE / "eng.m3u").read_text("utf-8", "replace")):
        add("eng", e)

    for name, src in (
        ("us.m3u", "us"),
        ("uk.m3u", "ukp"),
        ("ca.m3u", "cap"),
        ("au.m3u", "aup"),
        ("ie.m3u", "iep"),
        ("nz.m3u", "nzp"),
    ):
        for e in parse_m3u((CACHE / name).read_text("utf-8", "replace")):
            add(src, e)

    for e in parse_m3u((CACHE / "freetv.m3u").read_text("utf-8", "replace")):
        if country_of(base_id(e.get("tvg_id", ""))) in REGIONS:
            add("freetv", e)

    for name, src in (
        ("us_pluto.m3u", "pluto"),
        ("us_samsung.m3u", "samsung"),
        ("us_roku.m3u", "roku"),
        ("us_plex.m3u", "plex"),
        ("us_pbs.m3u", "pbs"),
        ("us_xumo.m3u", "xumo"),
        ("us_tubi.m3u", "tubi"),
    ):
        text = (CACHE / name).read_text("utf-8", "replace")
        for e in parse_m3u(text):
            if src == "pbs":
                add(src, e, force_id=pbs_id(e))
            else:
                add(src, e)

    for name, src in (
        ("uk_pluto.m3u", "pluto_uk"),
        ("uk_samsung.m3u", "samsung_uk"),
        ("ca_pluto.m3u", "pluto_ca"),
        ("ca_samsung.m3u", "samsung_ca"),
        ("au_samsung.m3u", "samsung_au"),
        ("nz_samsung.m3u", "samsung_nz"),
        ("ie_samsung.m3u", "samsung_ie"),
    ):
        path = CACHE / name
        if not path.exists():
            continue
        for e in parse_m3u(path.read_text("utf-8", "replace")):
            add(src, e)

    # Remaining URLs from the iptv-org stream list are useful fallbacks when a
    # playlist feed goes down. iptv-org marks these with quality/labels; we
    # keep the same filters as everything else.
    for s in load_json("streams.json"):
        cid = base_id(s.get("channel") or "")
        if not cid:
            continue
        country = country_of(cid)
        if country not in REGIONS:
            continue
        meta = channels.get(cid)
        if not meta or meta.get("closed") or meta.get("is_nsfw") or blocklist.get(cid):
            continue
        add(
            "api",
            {
                "tvg_id": cid,
                "name": meta.get("name", ""),
                "url": s["url"],
                "logo": meta.get("logo", ""),
            },
        )

    for e in parse_m3u((CACHE / "localnow.m3u").read_text("utf-8", "replace")):
        if re.search(r"michigan|detroit|lansing|grand rapids|flint|ann arbor", e["name"], re.I):
            add("localnow", e)

    write_json(DATA / "index.json", entries)

    by_src = defaultdict(int)
    for e in entries:
        by_src[e["source"]] += 1
    stats = {
        "total": len(entries),
        "by_source": dict(sorted(by_src.items())),
        "with_epg": sum(1 for e in entries if e["epg_sites"]),
        "geo": sum(1 for e in entries if e["geo"]),
        "needs_headers": sum(1 for e in entries if e["needs_headers"]),
        "closed": sum(1 for e in entries if e["closed"]),
        "nsfw": sum(1 for e in entries if e["nsfw"]),
    }
    write_json(DATA / "stats.json", stats)
    print(json.dumps(stats, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
