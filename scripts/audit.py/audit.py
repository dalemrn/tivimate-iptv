"""Daily channel audit.

Reads the freshly probed lineup, pulls channels that are not working into a
persistent watchlist, keeps trying to restore them on every run, and looks for
new TSN/premium channels in the current upstream index.

Priority channels (ESPN and Tennis Channel) are never pulled.  Geo-blocked
streams (HTTP 400/403) stay in the playlist labelled as geo-blocked, matching
the project's VPN policy; hard failures (404/401/410/notvideo/etc.) are pulled.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import re
import sys
from pathlib import Path

import yaml

import probe
from common import CONFIG, DATA, clean_name, is_radio_entry

LINEUP = CONFIG / "lineup.yml"
WATCHLIST = CONFIG / "watchlist.json"

PRIORITY_NAMES = {"Tennis Channel", "ESPN"}
ACCEPTABLE_STATES = {"ok", "dash", "http400", "http403"}
PREFERRED_STATES = {"ok", "dash"}

GROUP_RE = re.compile(r"^  ([A-Za-z][A-Za-z0-9 ]*):\s*$")
ENTRY_RE = re.compile(r"^    - \{.*\}\s*$")

PREMIUM_RE = re.compile(
    r"^(?:HBO|Showtime|Starz|Cinemax|MGM\+|Epix|The Movie Channel|TMC)(?:\b|\s|$)", re.I
)
TSN_RE = re.compile(r"\bTSN\b|^TSN[0-9K ]|TSN The Ocho", re.I)
NON_ENGLISH_RE = re.compile(
    r"\b(?:Latin|Asia|Poland|Romania|Czech|Hungary|Brazil|Brasil|Espanol|Español|"
    r"Portugal|France|Germany|Italy|Netherlands|Belgium|Spain|Turkey|India|"
    r"Philippines|Malaysia|Singapore|Hong Kong|Australia|México|Mexico)\b",
    re.I,
)

_PROBE_CACHE: dict[str, str] = {}


def parse_entry_line(line: str) -> dict | None:
    stripped = line.strip()
    if not stripped.startswith("- "):
        return None
    try:
        obj = yaml.safe_load(stripped[2:])
    except Exception:  # noqa: BLE001
        return None
    return obj if isinstance(obj, dict) else None


class LineupDoc:
    def __init__(self, path: Path):
        self.path = path
        self.lines = path.read_text("utf-8").splitlines()
        self.dirty = False

    def entries(self):
        group = None
        for idx, line in enumerate(self.lines):
            m = GROUP_RE.match(line)
            if m:
                group = m.group(1)
                continue
            if group and ENTRY_RE.match(line):
                data = parse_entry_line(line)
                if data:
                    yield idx, group, data, line

    def find(self, group: str, name: str, id_: str | None = None):
        fallback = None
        for idx, g, data, line in self.entries():
            if g == group and data.get("name") == name:
                if id_ is None or data.get("id") == id_:
                    return idx, data, line
                fallback = (idx, data, line)
        return fallback

    def remove(self, idx: int) -> str:
        line = self.lines.pop(idx)
        self.dirty = True
        return line

    def replace(self, idx: int, line: str) -> None:
        self.lines[idx] = line
        self.dirty = True

    def add(self, group: str, line: str) -> None:
        start = None
        next_header = None
        for i, l in enumerate(self.lines):
            m = GROUP_RE.match(l)
            if m:
                if start is None:
                    if m.group(1) == group:
                        start = i
                elif start is not None:
                    next_header = i
                    break
        if start is None:
            # Append a new group at the end.
            self.lines.extend([f"  {group}:", line])
            self.dirty = True
            return
        insertion = next_header if next_header is not None else len(self.lines)
        while insertion > start + 1 and not self.lines[insertion - 1].strip():
            insertion -= 1
        self.lines.insert(insertion, line)
        self.dirty = True

    def save(self) -> None:
        if self.dirty:
            self.path.write_text("\n".join(self.lines) + "\n", "utf-8")


def set_url(line: str, url: str) -> str:
    new_line = re.sub(
        r'(?<![\w])url:\s*(?:"[^"]*"|\'[^\']*\'|[^,}\s]+)',
        lambda _m: f'url: "{url}"',
        line,
        count=1,
    )
    if new_line == line:
        idx = line.rfind("}")
        if idx < 0:
            return line + f', url: "{url}"'
        new_line = line[:idx].rstrip() + f', url: "{url}"' + line[idx:]
    return new_line


def load_index() -> list[dict]:
    path = DATA / "index.json"
    if not path.exists():
        return []
    return json.loads(path.read_text("utf-8"))


def load_watchlist() -> list[dict]:
    if not WATCHLIST.exists():
        return []
    try:
        data = json.loads(WATCHLIST.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return data.get("channels", []) if isinstance(data, dict) else []


def save_watchlist(channels: list[dict]) -> None:
    WATCHLIST.write_text(
        json.dumps({"channels": channels}, ensure_ascii=False, indent=1) + "\n",
        "utf-8",
    )


def index_candidates(index: list[dict], base: str, exclude: set[str] | None = None) -> list[str]:
    exclude = exclude or set()
    result: list[str] = []
    for e in index:
        if e.get("base") != base:
            continue
        if e.get("needs_headers") or e.get("closed") or e.get("nsfw") or e.get("blocked"):
            continue
        if e.get("replaced_by"):
            continue
        url = e.get("url") or ""
        if not url or url in exclude or url.startswith(("pluto-roku://", "pluto-ca-roku://")):
            continue
        if is_radio_entry(e.get("raw_name") or e.get("name", ""), url, e.get("categories")):
            continue
        if url not in result:
            result.append(url)
        if len(result) >= 16:
            break
    return result


def probe_url(url: str) -> str:
    if url not in _PROBE_CACHE:
        _PROBE_CACHE[url] = probe.status(url)
    return _PROBE_CACHE[url]


def pick_working(urls: list[str]) -> tuple[str, str] | None:
    urls = list(dict.fromkeys(u for u in urls if u))
    if not urls:
        return None
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        states = list(pool.map(probe_url, urls))
    for url, state in zip(urls, states):
        if state in PREFERRED_STATES:
            return url, state
    for url, state in zip(urls, states):
        if state in ACCEPTABLE_STATES:
            return url, state
    return None


def watch_entry(group: str, data: dict, line: str, reason: str) -> dict:
    return {
        "group": group,
        "name": data.get("name", ""),
        "id": data.get("id", ""),
        "line": line,
        "reason": reason,
        "removed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
    }


def main() -> int:
    lineup_path = DATA / "lineup.json"
    if not lineup_path.exists():
        print("audit: data/lineup.json missing; run resolve+probe first", file=sys.stderr)
        return 1
    lineup = json.loads(lineup_path.read_text("utf-8"))
    index = load_index()
    doc = LineupDoc(LINEUP)
    watch = load_watchlist()
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    pulled: list[str] = []
    replaced: list[str] = []
    restored: list[str] = []
    added: list[str] = []
    kept_priority: list[str] = []

    # ---- active channels: replace if possible, otherwise pull ----
    lineup_by_key = {(x.get("group"), x.get("name")): x for x in lineup}

    # Pull configured channels that resolve could not even produce.
    missing_config = []
    for _idx, group, data, _line in list(doc.entries()):
        name = data.get("name", "")
        if (group, name) not in lineup_by_key and name not in PRIORITY_NAMES:
            missing_config.append((group, name))
    for group, name in missing_config:
        found = doc.find(group, name)
        if not found:
            continue
        idx, data, line = found
        doc.remove(idx)
        watch.append(watch_entry(group, data, line, "no-candidates"))
        pulled.append(name)

    # Audit the resolved lineup.  Always re-find the config line before
    # editing because earlier removals shift line numbers.
    for item in lineup:
        name = item.get("name", "")
        group = item.get("group", "")
        state = item.get("probe", "unknown")
        if state in ACCEPTABLE_STATES:
            continue
        cfg = doc.find(group, name)
        if cfg is None:
            for _idx, g, data, line in doc.entries():
                if data.get("name") == name:
                    cfg = (_idx, data, line)
                    group = g
                    break
        data = cfg[1] if cfg else {"name": name, "id": item.get("source_id", "")}
        line = cfg[2] if cfg else ""

        # Re-check once; a transient probe failure should not pull a channel.
        recheck = probe.status(item.get("url", ""))
        if recheck in ACCEPTABLE_STATES:
            continue

        base = data.get("id") or item.get("source_id", "")
        urls: list[str] = []
        if item.get("url"):
            urls.append(item["url"])
        for c in item.get("candidates") or []:
            if c.get("url"):
                urls.append(c["url"])
        urls.extend(index_candidates(index, base, set(urls)))
        working = pick_working(urls)
        if working:
            url, st = working
            found = doc.find(group, name)
            if found and found[2]:
                doc.replace(found[0], set_url(found[2], url))
                replaced.append(f"{name} ({state}->{st})")
                continue

        if name in PRIORITY_NAMES:
            kept_priority.append(name)
            continue

        found = doc.find(group, name)
        if found:
            idx, data, line = found
            doc.remove(idx)
        watch.append(watch_entry(group, data, line, recheck or state))
        pulled.append(name)

    # ---- watchlist: try to restore on every run ----
    remaining_watch: list[dict] = []
    active_keys = {(g, d.get("name")) for _i, g, d, _l in doc.entries()}
    active_ids = {str(d.get("id", "")) for _i, _g, d, _l in doc.entries()}
    active_names = {d.get("name", "") for _i, _g, d, _l in doc.entries()}
    active_urls = {str(d.get("url", "")) for _i, _g, d, _l in doc.entries() if d.get("url")}

    for w in watch:
        name = w.get("name", "")
        group = w.get("group", "")
        base = w.get("id", "")
        line = w.get("line", "")
        if not line:
            remaining_watch.append(w)
            continue
        if (group, name) in active_keys or base in active_ids or name in active_names:
            continue  # already present; drop duplicate watch entry
        orig = parse_entry_line(line) or {}
        urls: list[str] = []
        orig_url = orig.get("url")
        if orig_url and not str(orig_url).startswith(("pluto-roku://", "pluto-ca-roku://")):
            urls.append(str(orig_url))
        urls.extend(index_candidates(index, base, set(urls)))
        working = pick_working(urls)
        if not working:
            remaining_watch.append(w)
            continue
        url, _st = working
        new_line = set_url(line, url)
        doc.add(group, new_line)
        active_keys.add((group, name))
        active_ids.add(base)
        active_names.add(name)
        active_urls.add(url)
        restored.append(name)

    # ---- discover new TSN / premium channels in the index ----
    wanted: dict[str, tuple[str, str]] = {}  # base -> (group, display name)
    for e in index:
        base = e.get("base") or ""
        name = e.get("name") or ""
        if not base or base in active_ids or base in {w.get("id") for w in remaining_watch}:
            continue
        country = (e.get("country") or "").lower()
        if e.get("needs_headers") or e.get("closed") or e.get("nsfw") or e.get("blocked"):
            continue
        if TSN_RE.search(name) or base.startswith("TSN"):
            wanted.setdefault(base, ("Sports", clean_name(name) or base))
        elif country in ("us", "ca") and PREMIUM_RE.match(name) and not NON_ENGLISH_RE.search(name):
            wanted.setdefault(base, ("Movies", clean_name(name) or base))

    for base, (group, display) in sorted(wanted.items()):
        if base in active_ids or display in active_names:
            continue
        urls = index_candidates(index, base)
        working = pick_working(urls[:8])
        if not working:
            continue
        url, _st = working
        if url in active_urls:
            continue
        line = f'    - {{ name: "{display}", id: {base}, url: "{url}" }}'
        doc.add(group, line)
        active_ids.add(base)
        active_names.add(display)
        active_urls.add(url)
        added.append(f"{display} [{group}]")

    doc.save()
    save_watchlist(remaining_watch)

    print(
        f"audit {today}: {len(lineup)} checked, {len(pulled)} pulled, "
        f"{len(replaced)} replaced, {len(restored)} restored, {len(added)} added, "
        f"{len(remaining_watch)} watching"
    )
    if replaced:
        print("  replaced: " + ", ".join(replaced))
    if pulled:
        print("  pulled: " + ", ".join(pulled))
    if restored:
        print("  restored: " + ", ".join(restored))
    if added:
        print("  added: " + ", ".join(added))
    if kept_priority:
        print("  priority kept: " + ", ".join(kept_priority))
    if remaining_watch:
        print("  watchlist: " + ", ".join(w.get("name", "?") for w in remaining_watch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
