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
    is_radio_entry,
    load_json,
    norm_name,
    parse_m3u,
    quality_of,
    write_json,
)

REGIONS = {"us", "uk", "ca", "au", "ie", "nz"}
FAST_SRCS = {
    "pluto", "samsung", "roku", "plex", "xumo", "tubi",
    "stirr", "vizio", "firetv", "amagi", "frequency", "sofast", "distro", "tcl",
    "cbsn", "rakuten", "stingray", "mjh_all",
}
SOURCE_COUNTRY = {
    "us": "us", "ukp": "uk", "cap": "ca", "aup": "au", "iep": "ie", "nzp": "nz",
    "pluto": "us", "samsung": "us", "roku": "us", "plex": "us", "pbs": "us",
    "xumo": "us", "tubi": "us", "stirr": "us", "vizio": "us", "firetv": "us",
    "amagi": "us", "frequency": "us", "sofast": "us", "distro": "us", "tcl": "us",
    "cbsn": "us", "pluto_uk": "uk", "samsung_uk": "uk", "rakuten_uk": "uk",
    "bbc_uk": "uk", "pluto_ca": "ca", "samsung_ca": "ca", "stingray_ca": "ca",
    "samsung_au": "au", "samsung_nz": "nz", "samsung_ie": "ie", "localnow": "us",
}
# Bare playlist names that do not normalise to their iptv-org channel name.
NAME_ALIASES = {
    "t2tennischannel": "TennisChannel2.us",
    "t2tennis": "TennisChannel2.us",
    "t2": "TennisChannel2.us",
    "pickleballtv": "PickleballTV.us",
    "pickleball": "PickleballTV.us",
}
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
    mjh_logos = {
        svc: {cid: info.get("logo", "") for cid, info in chans.items() if info.get("logo")}
        for svc, chans in mjh.items()
    }

    entries: list[dict] = []
    by_key: dict[tuple[str, str], dict] = {}
    radio_excluded = 0

    ids_by_norm: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for c in load_json("channels.json"):
        if c.get("country", "").lower() in REGIONS:
            ids_by_norm[norm_name(c.get("name", ""))].append(
                (c.get("country", "").lower(), c["id"])
            )

    def lookup_id(name: str, country: str) -> str:
        norm = norm_name(name)
        if norm in NAME_ALIASES:
            return NAME_ALIASES[norm]
        matches = [cid for cc, cid in ids_by_norm.get(norm, []) if not country or cc == country]
        if not matches:
            matches = [cid for cc, cid in ids_by_norm.get(norm, []) if cc == "us"]
        return matches[0] if len(matches) == 1 else ""

    def add(src: str, e: dict, *, force_id: str | None = None, default_country: str = "") -> None:
        nonlocal radio_excluded
        url = e.get("url", "")
        if not url:
            return
        raw_id = force_id or e.get("tvg_id", "")
        cid = base_id(raw_id)
        name = clean_name(e.get("name", ""))
        meta = channels.get(cid, {})
        if not name or UA_LIKE.search(e.get("name", "")):
            name = meta.get("name", "") or name
        default_country = default_country or SOURCE_COUNTRY.get(src, "")
        if not cid and name:
            matched = lookup_id(name, default_country)
            if matched:
                cid = matched
                raw_id = raw_id or matched
                meta = channels.get(cid, {})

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
        elif src == "mjh_all":
            mjh_id = raw_id or cid
            mjh_svc = "all"

        if is_radio_entry(name, url, meta.get("categories")):
            radio_excluded += 1
            return

        key = (cid or norm_name(name), url)
        if key in by_key:
            if mjh_id and not by_key[key]["mjh_id"]:
                by_key[key]["mjh_id"] = mjh_id
                by_key[key]["mjh_svc"] = mjh_svc
            return

        rec = streams_by_url.get(url)
        # Use only this URL's own upstream labels. Aggregating labels from every
        # feed of the channel falsely marked working streams as Geo-blocked.
        labels = set(rec.get("labels") or []) if rec else set()
        needs_headers = bool(
            (rec and (rec.get("referrer") or rec.get("user_agent")))
            or e.get("referrer")
            or e.get("user_agent")
        )
        meta = channels.get(cid, {})
        country = country_of(cid) or meta.get("country", "").lower()
        if country not in REGIONS:
            country = default_country if default_country in REGIONS else ""
        if src == "mjh_all" and not country:
            group = (e.get("group_raw") or "").lower()
            country = "nz" if group == "nz" else "au"

        mjh_id = None
        if src == "pluto":
            m = PLUTO_RE.search(url)
            mjh_id = m.group(1) if m else None
        elif src in ("samsung", "roku"):
            mjh_id = mjh_by_norm[src].get(norm_name(name))
        elif src == "mjh_all":
            mjh_id = raw_id or cid

        mjh_logo = ""
        if mjh_id and mjh_svc:
            mjh_logo = mjh_logos.get(mjh_svc, {}).get(mjh_id, "")
        entry = {
            "source": src,
            "fast": src.split("_")[0] in FAST_SRCS,
            "id": raw_id or cid,
            "base": cid,
            "name": name,
            "raw_name": e.get("name", ""),
            "group_raw": e.get("group_raw", ""),
            "url": url,
            "logo": e.get("logo", "") or meta.get("logo", "") or mjh_logo,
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

    for name, src, cc in (
        ("us.m3u", "us", "us"),
        ("uk.m3u", "ukp", "uk"),
        ("ca.m3u", "cap", "ca"),
        ("au.m3u", "aup", "au"),
        ("ie.m3u", "iep", "ie"),
        ("nz.m3u", "nzp", "nz"),
    ):
        for e in parse_m3u((CACHE / name).read_text("utf-8", "replace")):
            add(src, e, default_country=cc)

    for e in parse_m3u((CACHE / "freetv.m3u").read_text("utf-8", "replace")):
        if country_of(base_id(e.get("tvg_id", ""))) in REGIONS:
            add("freetv", e, default_country=country_of(base_id(e.get("tvg_id", ""))))

    for name, src, cc in (
        ("us_pluto.m3u", "pluto", "us"),
        ("us_samsung.m3u", "samsung", "us"),
        ("us_roku.m3u", "roku", "us"),
        ("us_plex.m3u", "plex", "us"),
        ("us_pbs.m3u", "pbs", "us"),
        ("us_xumo.m3u", "xumo", "us"),
        ("us_tubi.m3u", "tubi", "us"),
        ("us_stirr.m3u", "stirr", "us"),
        ("us_vizio.m3u", "vizio", "us"),
        ("us_firetv.m3u", "firetv", "us"),
        ("us_amagi.m3u", "amagi", "us"),
        ("us_frequency.m3u", "frequency", "us"),
        ("us_sofast.m3u", "sofast", "us"),
        ("us_distro.m3u", "distro", "us"),
        ("us_tcl.m3u", "tcl", "us"),
        ("us_cbsn.m3u", "cbsn", "us"),
    ):
        text = (CACHE / name).read_text("utf-8", "replace")
        for e in parse_m3u(text):
            if src == "pbs":
                add(src, e, force_id=pbs_id(e), default_country=cc)
            else:
                add(src, e, default_country=cc)

    for name, src, cc in (
        ("uk_pluto.m3u", "pluto_uk", "uk"),
        ("uk_samsung.m3u", "samsung_uk", "uk"),
        ("uk_rakuten.m3u", "rakuten_uk", "uk"),
        ("uk_bbc.m3u", "bbc_uk", "uk"),
        ("ca_pluto.m3u", "pluto_ca", "ca"),
        ("ca_samsung.m3u", "samsung_ca", "ca"),
        ("ca_stingray.m3u", "stingray_ca", "ca"),
        ("au_samsung.m3u", "samsung_au", "au"),
        ("nz_samsung.m3u", "samsung_nz", "nz"),
        ("ie_samsung.m3u", "samsung_ie", "ie"),
    ):
        path = CACHE / name
        if not path.exists():
            continue
        for e in parse_m3u(path.read_text("utf-8", "replace")):
            add(src, e, default_country=cc)

    mjh_all = CACHE / "mjh_all.m3u"
    if mjh_all.exists():
        for e in parse_m3u(mjh_all.read_text("utf-8", "replace")):
            add("mjh_all", e)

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
        "radio_excluded": radio_excluded,
    }
    write_json(DATA / "stats.json", stats)
    print(json.dumps(stats, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
