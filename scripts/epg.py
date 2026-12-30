"""Build public/epg.xml from grabbed sites, MJH XMLTV feeds and local shifts.

Each channel carries an ordered list of guide candidates. MJH feeds are
downloaded directly; everything else goes through the iptv-org grabber. A
candidate is only accepted when it actually contains programmes around today,
so stale upstream feeds fall through to the next source.
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from common import CACHE, DATA, PUBLIC, fetch, format_display_name

GRABBER = CACHE.parent / ".grabber"
GRAB_DIR = CACHE / "grab"
DAYS = 4
MAX_CONNECTIONS = 2
DELAY_MS = 500
MAX_ROUNDS = 12
FRESH_PAST_HOURS = 6
FRESH_FUTURE_HOURS = 72

SHIFT_RE = re.compile(r"^([+-]\d+)h$")


def classify(guide: str):
    if guide.startswith("mjh:"):
        path, _, ident = guide[4:].partition("#")
        return "mjh", path, ident
    if guide.startswith("adultswim:"):
        return "adultswim", "adultswim.com", guide.split(":", 1)[1]
    if guide.startswith("tvwatch:"):
        return "tvwatch", "tvwatch.app", guide.split(":", 1)[1]
    if guide.startswith("xmltv:"):
        rest = guide[6:]
        url, sep, ident = rest.rpartition("#")
        if not sep:
            url, ident = rest, ""
        return "xmltv", url, ident
    if guide.startswith("static:"):
        return "static", "", guide.split(":", 1)[1]
    if guide.startswith("shift:"):
        rest = guide[6:]
        offset, _, target = rest.partition(":")
        return "shift", offset, target
    site, _, site_id = guide.partition(":")
    if "." not in site:
        site += ".com"
    return "grab", site, site_id


def adultswim_programs(slug: str) -> list[tuple[str, str, str, str]]:
    """Build a schedule from the official Adult Swim stream page.

    The marathon page embeds its rolling episode schedule (epoch milliseconds
    plus duration) in __NEXT_DATA__. Programmes are stretched to the next
    episode start so the short ad-break gaps do not leave TiviMate without a
    current programme.
    """
    url = f"https://www.adultswim.com/streams/{slug}"
    cache_name = "adultswim_" + re.sub(r"[^A-Za-z0-9]+", "_", slug) + ".html"
    try:
        body = fetch(url, cache_name, max_age_hours=0.5)
    except Exception as exc:  # noqa: BLE001 - fall back to a cached page if any
        cached = CACHE / cache_name
        if not cached.exists():
            print(f"   WARN adultswim:{slug} unavailable ({exc})")
            return []
        body = cached.read_bytes()
    html = body.decode("utf-8", "replace")
    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        print(f"   WARN adultswim:{slug} has no schedule payload")
        return []
    try:
        state = json.loads(match.group(1))["props"]["__REDUX_STATE__"]
        marathon = state["marathon"]
    except (KeyError, TypeError, ValueError) as exc:
        print(f"   WARN adultswim:{slug} schedule unreadable ({exc})")
        return []
    episodes = []
    seen = set()
    for items in marathon.values():
        for ep in items:
            start_ms = ep.get("startTime")
            duration = ep.get("duration")
            if start_ms is None or not duration or start_ms in seen:
                continue
            seen.add(start_ms)
            start = dt.datetime.fromtimestamp(
                start_ms / 1000, tz=dt.timezone.utc
            )
            stop = start + dt.timedelta(seconds=float(duration))
            title = ep.get("episodeName") or ep.get("seriesName") or "Programme"
            if ep.get("seriesName") and ep.get("episodeName"):
                title = f"{ep['seriesName']} - {ep['episodeName']}"
            episodes.append((start, stop, title))
    episodes.sort(key=lambda row: row[0])
    programs: list[tuple[str, str, str, str]] = []
    for idx, (start, stop, title) in enumerate(episodes):
        if idx + 1 < len(episodes):
            next_start = episodes[idx + 1][0]
            if next_start > start:
                stop = next_start
        programs.append(
            (
                start.strftime("%Y%m%d%H%M%S +0000"),
                stop.strftime("%Y%m%d%H%M%S +0000"),
                title,
                "",
            )
        )
    return programs


def tvwatch_programs(slug: str) -> list[tuple[str, str, str, str]]:
    """Read a channel schedule from the JSON embedded in a TvWatch page.

    TvWatch refreshes its guides throughout the day and keeps the full
    multi-day schedule in a single JSON blob, which avoids the stale MJH
    Foxtel feed and the broken Foxtel site scrape.
    """
    url = f"https://tvwatch.app/channel/{slug}"
    cache_name = "tvwatch_" + re.sub(r"[^A-Za-z0-9]+", "_", slug) + ".html"
    try:
        body = fetch(url, cache_name, max_age_hours=0.5)
    except Exception as exc:  # noqa: BLE001 - fall back to a cached page if any
        cached = CACHE / cache_name
        if not cached.exists():
            print(f"   WARN tvwatch:{slug} unavailable ({exc})")
            return []
        body = cached.read_bytes()
    html = body.decode("utf-8", "replace")
    match = re.search(
        r'<script id="guide-data" type="application/json">(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        print(f"   WARN tvwatch:{slug} has no guide payload")
        return []
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        print(f"   WARN tvwatch:{slug} guide unreadable ({exc})")
        return []
    entries = data.get("channels") or []
    preferred = [e for e in entries if e.get("slug") == slug] or entries
    for entry in preferred:
        programs: list[tuple[str, str, str, str]] = []
        for prog in entry.get("programmes") or []:
            start_ms = prog.get("start")
            end_ms = prog.get("end")
            title = (prog.get("title") or "").strip()
            if (
                not isinstance(start_ms, (int, float))
                or not isinstance(end_ms, (int, float))
                or end_ms <= start_ms
            ):
                continue
            start = dt.datetime.fromtimestamp(start_ms / 1000, tz=dt.timezone.utc)
            stop = dt.datetime.fromtimestamp(end_ms / 1000, tz=dt.timezone.utc)
            programs.append(
                (
                    start.strftime("%Y%m%d%H%M%S +0000"),
                    stop.strftime("%Y%m%d%H%M%S +0000"),
                    title,
                    "",
                )
            )
        if programs:
            programs.sort(key=lambda row: (row[0], row[1]))
            return programs
    return []


def xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def mjh_file(path: str) -> Path:
    return CACHE / ("mjh_" + re.sub(r"[^A-Za-z0-9]+", "_", path) + ".xml.gz")


def fetch_mjh(path: str) -> ET.Element | None:
    dest = mjh_file(path)
    try:
        fetch(f"https://i.mjh.nz/{path}.xml.gz", dest.name, max_age_hours=6)
    except Exception as exc:  # noqa: BLE001 - a dead source must not fail the build
        if not dest.exists():
            print(f"   WARN mjh:{path} unavailable ({exc})")
            return None
    try:
        with gzip.open(dest, "rb") as fh:
            return ET.fromstring(fh.read())
    except Exception as exc:  # noqa: BLE001
        print(f"   WARN mjh:{path} unreadable ({exc})")
        return None


def fetch_xmltv(url: str) -> ET.Element | None:
    """Fetch a third-party XMLTV feed (plain or gzip) into the cache."""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    dest = CACHE / f"xmltv_{digest}.xml"
    try:
        body = fetch(url, dest.name, max_age_hours=6)
    except Exception as exc:  # noqa: BLE001 - a dead source must not fail the build
        if not dest.exists():
            print(f"   WARN xmltv:{url} unavailable ({exc})")
            return None
        body = dest.read_bytes()
    try:
        if body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        return ET.fromstring(body)
    except Exception as exc:  # noqa: BLE001
        print(f"   WARN xmltv:{url} unreadable ({exc})")
        return None


def write_grab_channels(pairs: list[tuple[str, str, str, str]]) -> Path:
    GRAB_DIR.mkdir(parents=True, exist_ok=True)
    path = GRAB_DIR / "channels.xml"
    rows = [
        f'  <channel site="{xml_escape(site)}" site_id="{xml_escape(sid)}" '
        f'lang="en" xmltv_id="{xml_escape(tvg)}">{xml_escape(name)}</channel>'
        for tvg, site, sid, name in pairs
    ]
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<channels>\n'
        + "\n".join(rows)
        + "\n</channels>\n",
        "utf-8",
    )
    return path


def run_grabber(channels: Path, output: Path, curr_date: str) -> None:
    cmd = [
        "npm", "run", "grab", "---",
        f"--channels={channels}",
        f"--output={output}",
        f"--days={DAYS}",
        f"--maxConnections={MAX_CONNECTIONS}",
        f"--delay={DELAY_MS}",
    ]
    env = os.environ.copy()
    # Start from the previous UTC day so evening schedules west of UTC are
    # included even when the build runs just after midnight UTC.
    env["CURR_DATE"] = curr_date
    result = subprocess.run(cmd, cwd=GRABBER, capture_output=True, text=True, env=env)
    if result.returncode != 0:
        print(result.stdout[-1500:])
        print(result.stderr[-1500:])
        raise SystemExit("grabber failed")
    ok = sum(1 for ln in result.stdout.splitlines() if "programs)" in ln)
    print(f"   grabbed {ok} channel-days")


def program_tuple(prog: ET.Element) -> tuple[str, str, str, str]:
    return (
        prog.get("start", ""),
        prog.get("stop", ""),
        (prog.findtext("title") or "").strip(),
        (prog.findtext("desc") or "").strip(),
    )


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


def is_fresh(progs: list[tuple[str, str, str, str]], now: dt.datetime) -> bool:
    """True when a programme covers the current moment.

    A guide that only starts hours in the future shows "No program" in
    TiviMate, so future-only schedules must fall through to another source.
    """
    if not progs:
        return False
    for start, stop, _, _ in progs:
        s = parse_ts(start)
        e = parse_ts(stop)
        if s and e and s <= now < e:
            return True
    return False


def has_upcoming(progs: list[tuple[str, str, str, str]], now: dt.datetime) -> bool:
    """True when a guide has programmes later in the output window."""
    horizon = now + dt.timedelta(days=4)
    for start, stop, _, _ in progs:
        s = parse_ts(start)
        e = parse_ts(stop)
        if s and e and e > now and s < horizon:
            return True
    return False


def static_programs(label: str, now: dt.datetime) -> list[tuple[str, str, str, str]]:
    """Fallback label block used when no reliable schedule covers the channel."""
    start = (now - dt.timedelta(days=1)).replace(microsecond=0)
    stop = (now + dt.timedelta(days=4)).replace(microsecond=0)
    return [
        (
            start.strftime("%Y%m%d%H%M%S +0000"),
            stop.strftime("%Y%m%d%H%M%S +0000"),
            label,
            "",
        )
    ]


def fill_static_gaps(
    progs: list[tuple[str, str, str, str]], label: str, now: dt.datetime
) -> list[tuple[str, str, str, str]]:
    """Cover missing windows in an otherwise usable guide with a fallback label.

    Short-horizon FAST guides can end a few hours after a build, and some Plex
    feeds leave ad-break-sized holes. Filling uncovered gaps keeps TiviMate from
    showing "No program" without replacing real programme titles.
    """
    window_start = (now - dt.timedelta(days=1)).replace(microsecond=0)
    window_stop = (now + dt.timedelta(days=4)).replace(microsecond=0)
    intervals: list[tuple[dt.datetime, dt.datetime]] = []
    for start, stop, _, _ in progs:
        s = parse_ts(start)
        e = parse_ts(stop)
        if s and e and e > window_start and s < window_stop:
            intervals.append((max(s, window_start), min(e, window_stop)))
    intervals.sort()
    merged: list[tuple[dt.datetime, dt.datetime]] = []
    for s, e in intervals:
        if merged and s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    gaps: list[tuple[dt.datetime, dt.datetime]] = []
    cursor = window_start
    for s, e in merged:
        if s > cursor:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < window_stop:
        gaps.append((cursor, window_stop))
    out = list(progs)
    for s, e in gaps:
        if s <= now < e or (e - s) >= dt.timedelta(minutes=10):
            out.append(
                (
                    s.strftime("%Y%m%d%H%M%S +0000"),
                    e.strftime("%Y%m%d%H%M%S +0000"),
                    label,
                    "",
                )
            )
    return out


def shift_ts(value: str, hours: int) -> str:
    stamp = value.split(" ")[0]
    moment = dt.datetime.strptime(stamp, "%Y%m%d%H%M%S") + dt.timedelta(hours=hours)
    return moment.strftime("%Y%m%d%H%M%S") + " +0000"


def clean_programs(
    progs: list[tuple[str, str, str, str]],
) -> list[tuple[str, str, str, str]]:
    """Remove exact duplicates and overlapping entries for strict XMLTV clients."""
    seen: set[tuple[str, str, str, str]] = set()
    cleaned: list[tuple[str, str, str, str]] = []
    for start, stop, title, desc in sorted(progs, key=lambda row: (row[0], row[1])):
        if stop <= start:
            continue
        key = (start, stop, title, desc)
        if key in seen:
            continue
        seen.add(key)
        if cleaned and start < cleaned[-1][1]:
            prev_start, prev_stop, prev_title, prev_desc = cleaned[-1]
            if start == prev_start:
                if stop > prev_stop:
                    cleaned[-1] = (start, stop, title, desc)
                continue
            cleaned[-1] = (prev_start, start, prev_title, prev_desc)
        cleaned.append((start, stop, title, desc))
    return cleaned


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))
    now = dt.datetime.now(dt.timezone.utc)
    grab_start = (now - dt.timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    grab_curr_date = grab_start.strftime("%Y-%m-%dT%H:%M:%SZ")

    programs: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
    channels_meta: dict[str, dict] = {}
    queues: dict[str, list[str]] = {}
    shifts: dict[str, tuple[int, str]] = {}
    names: dict[str, str] = {}
    static_labels: dict[str, str] = {}

    for item in lineup:
        tvg = item["tvg_id"]
        names[tvg] = item["name"]
        refs = item.get("guide_alts") or ([item["guide"]] if item.get("guide") else [])
        label = next(
            (classify(ref)[2] for ref in refs if ref.startswith("static:")), None
        )
        if label:
            static_labels[tvg] = label
        else:
            # Every channel gets a last-resort label block. Real guide data is
            # always preferred, but a transient upstream outage should fill
            # the missing window instead of failing the entire Pages deploy.
            static_labels[tvg] = item.get("display_name") or item["name"]
        if refs and refs[0].startswith("shift:"):
            kind, offset, target = classify(refs[0])
            match = SHIFT_RE.match(offset)
            if kind == "shift" and match:
                shifts[tvg] = (int(match.group(1)), target)
            continue
        queue: list[str] = []
        for ref in refs:
            if ref not in queue:
                queue.append(ref)
        queues[tvg] = queue

    last_good_path = CACHE / "epg_last_good.json"
    try:
        last_good = json.loads(last_good_path.read_text("utf-8"))
    except (OSError, ValueError):
        last_good = {}

    mjh_cache: dict[str, dict | None] = {}
    xmltv_cache: dict[str, dict | None] = {}
    adultswim_cache: dict[str, list[tuple[str, str, str, str]]] = {}
    tvwatch_cache: dict[str, list[tuple[str, str, str, str]]] = {}
    static_cache: dict[str, list[tuple[str, str, str, str]]] = {}
    attempts: dict[tuple[str, str], int] = defaultdict(int)
    MAX_ATTEMPTS = 2

    def get_mjh_feed(path: str) -> dict | None:
        if path in mjh_cache:
            return mjh_cache[path]
        root = fetch_mjh(path)
        if root is None:
            mjh_cache[path] = None
            return None
        chans: dict[str, dict] = {}
        progs: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
        for ch in root.findall("channel"):
            cid = ch.get("id", "")
            icon = ch.find("icon")
            chans[cid] = {
                "name": (ch.findtext("display-name") or "").strip(),
                "icon": icon.get("src") if icon is not None else "",
            }
        for prog in root.findall("programme"):
            progs[prog.get("channel", "")].append(program_tuple(prog))
        feed = {"channels": chans, "programs": progs}
        mjh_cache[path] = feed
        print(f"   mjh {path}: {len(chans)} channels, {root_len(progs)} programmes")
        return feed

    def match_mjh(path: str, ident: str, allow_gap: bool = False) -> tuple[list, dict] | None:
        feed = get_mjh_feed(path)
        if not feed:
            return None
        chans = feed["channels"]
        cid = ident if ident in chans else None
        if cid is None and "-" in ident:
            suffix = ident.rsplit("-", 1)[-1]
            matches = [c for c in chans if c.endswith("-" + suffix)]
            if len(matches) == 1:
                cid = matches[0]
        if cid is None:
            return None
        progs = feed["programs"].get(cid, [])
        if not is_fresh(progs, now) and not (
            allow_gap and has_upcoming(progs, now)
        ):
            return None
        return progs, chans[cid]

    def drain_mjh() -> None:
        """Resolve every channel whose next candidate is an MJH feed."""
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            while queue and queue[0].startswith("mjh:"):
                ref = queue[0]
                _, path, ident = classify(ref)
                result = match_mjh(path, ident, allow_gap=tvg in static_labels)
                if result:
                    progs, meta = result
                    programs[tvg] = list(progs)
                    if meta.get("icon"):
                        channels_meta[tvg] = {"icon": meta["icon"]}
                    queue.clear()
                    break
                queue.pop(0)

    def get_xmltv_feed(url: str) -> dict | None:
        if url in xmltv_cache:
            return xmltv_cache[url]
        root = fetch_xmltv(url)
        if root is None:
            xmltv_cache[url] = None
            return None
        chans: dict[str, dict] = {}
        progs: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
        for ch in root.findall("channel"):
            cid = ch.get("id", "")
            icon = ch.find("icon")
            chans[cid] = {
                "name": (ch.findtext("display-name") or "").strip(),
                "icon": icon.get("src") if icon is not None else "",
            }
        for prog in root.findall("programme"):
            progs[prog.get("channel", "")].append(program_tuple(prog))
        feed = {"channels": chans, "programs": progs}
        xmltv_cache[url] = feed
        print(f"   xmltv {url}: {len(chans)} channels, {root_len(progs)} programmes")
        return feed

    def drain_xmltv() -> None:
        """Resolve channels whose next candidate is a direct XMLTV URL."""
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            while queue and queue[0].startswith("xmltv:"):
                ref = queue[0]
                _, url, ident = classify(ref)
                feed = get_xmltv_feed(url)
                if feed and ident in feed["channels"]:
                    progs = feed["programs"].get(ident, [])
                    if is_fresh(progs, now) or (
                        tvg in static_labels and has_upcoming(progs, now)
                    ):
                        programs[tvg] = list(progs)
                        meta = feed["channels"][ident]
                        if meta.get("icon"):
                            channels_meta[tvg] = {"icon": meta["icon"]}
                        queue.clear()
                        break
                queue.pop(0)

    for round_no in range(MAX_ROUNDS):
        drain_mjh()
        drain_xmltv()

        # Resolve Adult Swim marathon streams from their official page schedule.
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            if queue[0].startswith("adultswim:"):
                kind, _, slug = classify(queue[0])
                if kind == "adultswim":
                    if slug not in adultswim_cache:
                        adultswim_cache[slug] = adultswim_programs(slug)
                    progs = adultswim_cache[slug]
                    if progs and is_fresh(progs, now):
                        programs[tvg] = progs
                        queue.clear()
                    else:
                        queue.pop(0)

        # Resolve TvWatch channel guides from their embedded JSON schedules.
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            if queue[0].startswith("tvwatch:"):
                kind, _, slug = classify(queue[0])
                if kind == "tvwatch":
                    if slug not in tvwatch_cache:
                        tvwatch_cache[slug] = tvwatch_programs(slug)
                    progs = tvwatch_cache[slug]
                    if progs and is_fresh(progs, now):
                        programs[tvg] = progs
                        queue.clear()
                    else:
                        queue.pop(0)

        # Resolve static fallback labels (always cover the current moment).
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            if queue[0].startswith("static:"):
                kind, _, label = classify(queue[0])
                if kind == "static":
                    if label not in static_cache:
                        static_cache[label] = static_programs(label, now)
                    programs[tvg] = list(static_cache[label])
                    queue.clear()

        batch: list[tuple[str, str, str, str]] = []
        for tvg, queue in queues.items():
            if not queue or programs.get(tvg):
                continue
            kind, site, site_id = classify(queue[0])
            if kind == "grab":
                batch.append((tvg, site, site_id, names[tvg]))
            else:
                queue.pop(0)
        if not batch:
            break

        # Interleave sites so a single strict host is not hammered in one burst.
        buckets: dict[str, list] = defaultdict(list)
        for pair in batch:
            buckets[pair[1]].append(pair)
        ordered: list[tuple[str, str, str, str]] = []
        while any(buckets.values()):
            for site in sorted(buckets):
                if buckets[site]:
                    ordered.append(buckets[site].pop(0))

        sites = sorted({p[1] for p in ordered})
        print(f"  round {round_no + 1}: {len(ordered)} channels from {', '.join(sites)}")
        output = GRAB_DIR / f"grab{round_no}.xml"
        output.unlink(missing_ok=True)
        run_grabber(write_grab_channels(ordered), output, grab_curr_date)
        now = dt.datetime.now(dt.timezone.utc)

        fetched: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
        icons: dict[str, str] = {}
        if output.exists():
            root = ET.parse(output).getroot()
            for prog in root.findall("programme"):
                cid = prog.get("channel", "")
                fetched[cid].append(program_tuple(prog))
            for ch in root.findall("channel"):
                cid = ch.get("id", "")
                icon = ch.find("icon")
                if cid in fetched and icon is not None:
                    icons[cid] = icon.get("src", "")

        for tvg, _, _, _ in ordered:
            progs = fetched.get(tvg, [])
            fresh = is_fresh(progs, now)
            partial = tvg in static_labels and has_upcoming(progs, now)
            if progs and (fresh or partial):
                programs[tvg] = progs
                if icons.get(tvg):
                    channels_meta[tvg] = {"icon": icons[tvg]}
                queues[tvg] = []
            elif queues[tvg]:
                key = (tvg, queues[tvg][0])
                attempts[key] += 1
                if attempts[key] >= MAX_ATTEMPTS:
                    queues[tvg].pop(0)

    # ---- recover transient guide failures from last known good programme data ----
    for item in lineup:
        tvg = item["tvg_id"]
        if not programs.get(tvg) and last_good.get(tvg):
            programs[tvg] = [tuple(row) for row in last_good[tvg]]
            print(f"   cached guide fallback for {item['name']}")

    # ---- local time-shifted copies (PBS Kids zones) ----
    for tvg, (offset, source) in shifts.items():
        for start, stop, title, desc in programs.get(source, []):
            programs[tvg].append((shift_ts(start, offset), shift_ts(stop, offset), title, desc))
        if source in channels_meta:
            channels_meta[tvg] = dict(channels_meta[source])

    # ---- fill gaps for channels with real or static guide labels ----
    fill_now = dt.datetime.now(dt.timezone.utc)
    for item in lineup:
        tvg = item["tvg_id"]
        label = static_labels.get(tvg)
        if label:
            if programs.get(tvg):
                programs[tvg] = fill_static_gaps(programs[tvg], label, fill_now)
            else:
                programs[tvg] = static_programs(label, fill_now)

    try:
        last_good_path.write_text(
            json.dumps(
                {
                    tvg: programs.get(tvg, [])
                    for tvg in (item["tvg_id"] for item in lineup)
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "utf-8",
        )
    except OSError as exc:  # noqa: BLE001 - cache write must not fail the build
        print(f"   WARN could not save last-good guide cache ({exc})")

    # ---- emit ----
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="tivimate-iptv">']
    for item in lineup:
        tvg = item["tvg_id"]
        icon = item.get("logo") or channels_meta.get(tvg, {}).get("icon", "")
        display = item.get("display_name") or format_display_name(
            item["name"], item.get("country") or "us", item.get("geo", False)
        )
        lines.append(f'  <channel id="{xml_escape(tvg)}">')
        lines.append(f'    <display-name>{xml_escape(display)}</display-name>')
        if icon:
            lines.append(f'    <icon src="{xml_escape(icon)}"/>')
        lines.append("  </channel>")

    count = 0
    for item in lineup:
        tvg = item["tvg_id"]
        for start, stop, title, desc in clean_programs(programs.get(tvg, [])):
            lines.append(
                f'  <programme start="{start}" stop="{stop}" channel="{xml_escape(tvg)}">'
            )
            lines.append(f"    <title>{xml_escape(title)}</title>")
            if desc:
                lines.append(f"    <desc>{xml_escape(desc)}</desc>")
            lines.append("  </programme>")
            count += 1
    lines.append("</tv>")
    body = "\n".join(lines) + "\n"

    out = PUBLIC / "epg.xml"
    out.write_text(body, "utf-8")
    with gzip.open(PUBLIC / "epg.xml.gz", "wb") as fh:
        fh.write(body.encode("utf-8"))

    missing = [item for item in lineup if not programs.get(item["tvg_id"])]
    now = dt.datetime.now(dt.timezone.utc)
    stale = [
        item["name"]
        for item in lineup
        if programs.get(item["tvg_id"]) and not is_fresh(programs[item["tvg_id"]], now)
    ]
    print(f"  wrote {out} ({count} programmes, {out.stat().st_size / 1024 / 1024:.1f} MiB)")
    print(f"  guide coverage: {len(lineup) - len(missing)}/{len(lineup)}")
    if missing:
        print(f"  no programmes ({len(missing)}): {', '.join(i['name'] for i in missing)}")
    if stale:
        print(f"  stale only ({len(stale)}): {', '.join(stale)}")
    if missing or stale:
        print("ERROR: EPG coverage must be 100% and fresh for every channel")
        return 1
    return 0


def root_len(progs: dict[str, list]) -> int:
    return sum(len(v) for v in progs.values())


if __name__ == "__main__":
    sys.exit(main())
