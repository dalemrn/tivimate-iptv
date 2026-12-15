"""Check selected streams and fall back when a URL is clearly dead.

Geo-blocked responses (403/451/429), timeouts and server errors are kept: the
target device uses a VPN. Only 404/410, DNS/refused/no-route failures and HTML
error pages count as dead.
"""
from __future__ import annotations

import concurrent.futures
import json
import socket
import sys
import urllib.error
import urllib.request

from common import DATA, UA

DEAD_HINTS = (
    "name or service",
    "nodename",
    "getaddrinfo",
    "refused",
    "no route",
)


def status(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read(512)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            text = body.lstrip()[:128].lower()
            if text.startswith((b"<!doctype html", b"<html")):
                return "html"
            if "text/html" in ctype:
                return "html"
            if path_is_manifest(url) and text.startswith((b"<?xml", b"<mpd")):
                return "ok"
            return "ok"
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return "dead"
        return f"http{exc.code}"
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc)).lower()
        if any(hint in reason for hint in DEAD_HINTS):
            return "dead"
        return "timeout"
    except (socket.timeout, TimeoutError):
        return "timeout"
    except Exception:  # noqa: BLE001 - treat unknown failures as keep
        return "err"


def path_is_manifest(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return path.endswith((".mpd", ".m3u8", ".m3u"))


def main() -> int:
    lineup = json.loads((DATA / "lineup.json").read_text("utf-8"))

    urls: list[str] = []
    seen: set[str] = set()

    def remember(url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    for item in lineup:
        remember(item["url"])
        for cand in item.get("candidates", []):
            remember(cand["url"])

    with concurrent.futures.ThreadPoolExecutor(24) as pool:
        results = dict(zip(urls, pool.map(status, urls)))

    swapped = 0
    dead = []
    for item in lineup:
        ordered = [item["url"]] + [
            cand["url"] for cand in item.get("candidates", []) if cand["url"] != item["url"]
        ]
        chosen = None
        for url in ordered:
            state = results.get(url, "unknown")
            if state not in ("dead", "html"):
                chosen = url
                break
        if chosen and chosen != item["url"]:
            cand = next(c for c in item["candidates"] if c["url"] == chosen)
            item["url"] = cand["url"]
            item["source"] = cand["source"]
            item["source_id"] = cand["source_id"]
            item["quality"] = cand["quality"]
            if not item.get("logo"):
                item["logo"] = cand.get("logo", "")
            swapped += 1
        item["probe"] = results.get(item["url"], "unknown") if chosen else "dead"
        if not chosen:
            dead.append(item["name"])

    (DATA / "lineup.json").write_text(json.dumps(lineup, ensure_ascii=False, indent=1), "utf-8")

    counts: dict[str, int] = {}
    for item in lineup:
        counts[item["probe"]] = counts.get(item["probe"], 0) + 1
    print(f"probed {len(urls)} unique stream URLs across {len(lineup)} channels")
    print(f"status counts: {counts}")
    print(f"swapped {swapped} dead/HTML URLs for an alternate stream")
    if dead:
        print(f"no usable stream ({len(dead)}): {', '.join(dead)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
