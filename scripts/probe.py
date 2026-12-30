"""Deep-verify selected streams and fall back when a URL is broken.

Every HLS URL is followed from master -> variant -> a live segment, gzip
manifests are decoded and direct MPEG-TS endpoints (light-ott style) are
validated from their first bytes.

Geo-like failures (400/401/403/451/429, timeouts, 5xx) are kept and the
channel is labelled as Geo-blocked for its country: the target device uses a
VPN. Hard failures (404/410/204, DNS/refused/no-route, HTML/empty bodies,
manifests with no variant/segment, non-video garbage) are dead, and the next
candidate is tried. A working candidate always wins over a geo-blocked one.
"""
from __future__ import annotations

import concurrent.futures
import gzip
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from common import AUDIO_URL_RE, DATA, UA, format_display_name

TIMEOUT = 15
RETRIES = 3
MANIFEST_LIMIT = 512 * 1024
SEGMENT_LIMIT = 16 * 1024
MAX_DEPTH = 4

DEAD_HINTS = (
    "name or service",
    "nodename",
    "getaddrinfo",
    "temporary failure in name resolution",
    "refused",
    "no route",
)

DEAD_STATES = {
    "200-empty",
    "204",
    "badmanifest",
    "badseg",
    "dead",
    "depth",
    "dns",
    "empty",
    "html",
    "http401",
    "http404",
    "http410",
    "http429",
    "token403",
    "noseg",
    "noroute",
    "notmedia",
    "notvideo",
    "novar",
    "refused",
}


class FetchFail(Exception):
    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


def is_dead(state: str) -> bool:
    return state in DEAD_STATES


def is_geo_state(state: str) -> bool:
    return state not in ("ok", "dash") and not is_dead(state)


def _request(url: str, limit: int, timeout: float) -> tuple[int, object, bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            headers = resp.headers
            body = resp.read(limit) if limit > 0 else b""
            final_url = resp.geturl() or url
            return status, headers, body, final_url
    except urllib.error.HTTPError as exc:
        code = exc.code
        if code == 204:
            raise FetchFail("204") from exc
        if code == 401:
            # Auth failure: never mislabel as geo-blocked.
            raise FetchFail("http401") from exc
        if code == 403 and "token=test" in url:
            # Public restreamer test tokens get rate-limited/revoked; this
            # is a dead endpoint, not a geo-block.
            raise FetchFail("token403") from exc
        if code == 429:
            raise FetchFail("http429") from exc
        raise FetchFail(f"http{code}") from exc
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc)).lower()
        if isinstance(getattr(exc, "reason", None), socket.timeout):
            raise FetchFail("timeout") from exc
        if "timed out" in reason:
            raise FetchFail("timeout") from exc
        if "no route" in reason:
            raise FetchFail("noroute") from exc
        if "refused" in reason:
            raise FetchFail("refused") from exc
        if any(hint in reason for hint in DEAD_HINTS):
            raise FetchFail("dns") from exc
        raise FetchFail("err") from exc
    except (socket.timeout, TimeoutError) as exc:
        raise FetchFail("timeout") from exc
    except Exception as exc:  # noqa: BLE001 - unknown failures are geo-like/keep
        raise FetchFail("err") from exc


def _retryable(state: str) -> bool:
    return (
        state in ("timeout", "err", "http429", "token403")
        or state.startswith("http5")
        and len(state) == 7
    )


def get(url: str, limit: int, timeout: float = TIMEOUT) -> tuple[int, object, bytes, str]:
    last: FetchFail | None = None
    for attempt in range(RETRIES):
        try:
            return _request(url, limit, timeout)
        except FetchFail as exc:
            last = exc
            if attempt + 1 < RETRIES and _retryable(exc.state):
                # Give rate-limited restreamers a moment to recover before
                # declaring the endpoint dead.
                time.sleep(0.6 * (attempt + 1))
                continue
            raise
    raise last or FetchFail("err")


def save_headers(headers) -> dict:
    try:
        return {k.lower(): v for k, v in headers.items()}
    except Exception:  # noqa: BLE001
        return {}


def maybe_gunzip(headers_lower: dict, body: bytes) -> bytes:
    encoding = (headers_lower.get("content-encoding") or "").lower()
    if body.startswith(b"\x1f\x8b") or "gzip" in encoding:
        try:
            return gzip.decompress(body)
        except Exception:  # noqa: BLE001 - fall back to raw bytes
            pass
    return body


def looks_html(headers_lower: dict, body: bytes) -> bool:
    ctype = (headers_lower.get("content-type") or "").lower()
    if "text/html" in ctype or "application/xhtml" in ctype:
        return True
    head = body.lstrip()[:512].lower()
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))


def looks_text_error(body: bytes) -> bool:
    sample = body[:2048]
    if not sample:
        return True
    if sample.startswith(b"#EXTM3U"):
        return False
    printable = sum(1 for b in sample if 32 <= b < 127 or b in (9, 10, 13))
    return printable / len(sample) > 0.92


def path_has(url: str, suffixes: tuple[str, ...]) -> bool:
    path = urllib.parse.urlsplit(url).path.lower()
    return path.endswith(suffixes)


def check_segment(url: str) -> None:
    if AUDIO_URL_RE.search(url):
        raise FetchFail("notvideo")
    status, headers, body, _final = get(url, SEGMENT_LIMIT, timeout=10)
    headers = save_headers(headers)
    if status == 204 or not body:
        raise FetchFail("empty")
    if looks_html(headers, body):
        raise FetchFail("html")
    ctype = (headers.get("content-type") or "").lower()
    if ctype.startswith("audio/"):
        raise FetchFail("notvideo")
    if "json" in ctype:
        raise FetchFail("badseg")
    if body.lstrip()[:7] == b"#EXTM3U":
        # A variant pointing at another playlist is handled by the caller;
        # reaching here means a segment URI is itself a manifest.
        raise FetchFail("badseg")
    if looks_text_error(body):
        raise FetchFail("badseg")
    if len(body) < 188 and body[:1] != b"\x47":
        raise FetchFail("empty")
    # MPEG-TS starts with 0x47; fMP4 carries ftyp/moof. Anything else binary
    # is accepted as long as it is non-empty, non-HTML video/audio data.
    return None


def check_manifest(url: str, text: str, depth: int) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines or not lines[0].lstrip("\ufeff").startswith("#EXTM3U"):
        raise FetchFail("badmanifest")

    if any(ln.startswith("#EXT-X-STREAM-INF") for ln in lines):
        # Reject radio-style audio-only HLS masters. A video stream always has
        # a resolution or a video codec on at least one variant.
        variants = [ln for ln in lines if ln.startswith("#EXT-X-STREAM-INF")]
        has_video = False
        has_audio_codec = False
        for line in variants:
            upper = line.upper()
            codecs_m = re.search(r'CODECS="([^"]*)"', line, re.I)
            codecs = codecs_m.group(1).lower() if codecs_m else ""
            if "RESOLUTION=" in upper or any(
                codec in codecs
                for codec in ("avc1", "hvc1", "hev1", "vp9", "vp8", "av01", "mp4v", "dvh1", "dvhe")
            ):
                has_video = True
            if any(codec in codecs for codec in ("mp4a", "ac-3", "ec-3", "opus", "mp3")):
                has_audio_codec = True
        audio_media_only = any(
            line.startswith("#EXT-X-MEDIA") and "TYPE=AUDIO" in line.upper()
            for line in lines
        )
        if not has_video and (has_audio_codec or audio_media_only):
            raise FetchFail("notvideo")
        if depth >= MAX_DEPTH:
            raise FetchFail("depth")
        variant = None
        for idx, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                for nxt in lines[idx + 1:]:
                    if not nxt.startswith("#"):
                        variant = nxt
                        break
                if variant:
                    break
        if not variant:
            raise FetchFail("novar")
        return check_url(urllib.parse.urljoin(url, variant), depth + 1)

    segments = [ln for ln in lines if not ln.startswith("#")]
    if not segments:
        if any(
            line.startswith("#EXT-X-MEDIA") and "TYPE=AUDIO" in line.upper()
            for line in lines
        ):
            raise FetchFail("notvideo")
        raise FetchFail("noseg")
    if all(AUDIO_URL_RE.search(seg) for seg in segments):
        raise FetchFail("notvideo")

    tries: list[str] = []
    for seg in list(reversed(segments[-2:])) + [segments[0]]:
        if seg not in tries:
            tries.append(seg)
    last_state = "noseg"
    for seg in tries[:3]:
        try:
            check_segment(urllib.parse.urljoin(url, seg))
            return "ok"
        except FetchFail as exc:
            last_state = exc.state
            # Try another segment only for hard segment failures; a geo-like
            # response on every segment should remain geo-like.
            if not is_dead(exc.state):
                continue
    raise FetchFail(last_state)


def check_mpd(headers_lower: dict, body: bytes) -> str:
    if looks_html(headers_lower, body):
        raise FetchFail("html")
    if b"<MPD" in body or b"<mpd" in body:
        # DASH is kept as a fallback but not treated as a deep-verified OK
        # stream (no segment check). Prefer HLS when both are candidates.
        return "dash"
    raise FetchFail("badmanifest")


def check_url(url: str, depth: int = 0) -> str:
    if AUDIO_URL_RE.search(url):
        raise FetchFail("notvideo")
    status, headers, body, final_url = get(url, MANIFEST_LIMIT)
    headers = save_headers(headers)
    if status == 204:
        raise FetchFail("204")
    body = maybe_gunzip(headers, body)
    if not body.strip():
        raise FetchFail("empty")
    if looks_html(headers, body):
        raise FetchFail("html")

    ctype = (headers.get("content-type") or "").lower()
    if ctype.startswith("audio/"):
        raise FetchFail("notvideo")
    head = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:128]
    is_m3u = (
        head.startswith(b"#EXTM3U")
        or "mpegurl" in ctype
        or path_has(url, (".m3u8", ".m3u"))
    )
    if is_m3u:
        if not head.startswith(b"#EXTM3U"):
            raise FetchFail("badmanifest")
        return check_manifest(final_url, body.decode("utf-8", "replace"), depth)

    if path_has(url, (".mpd",)) or head.startswith(b"<?xml") or b"<MPD" in body[:2048]:
        return check_mpd(headers, body)

    # Direct stream (e.g. light-ott MPEG-TS endpoint with ?extension=ts).
    if looks_text_error(body):
        raise FetchFail("badseg")
    if len(body) < 188 and body[:1] != b"\x47":
        raise FetchFail("empty")
    return "ok"


def status(url: str) -> str:
    try:
        return check_url(url)
    except FetchFail as exc:
        return exc.state
    except Exception:  # noqa: BLE001 - keep unknown failures as geo-like
        return "err"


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
    swapped_names: list[str] = []
    dead: list[str] = []
    for item in lineup:
        original_url = item["url"]
        orig_state = results.get(original_url, "dead")
        if is_dead(orig_state):
            # Re-check a dead configured URL once sequentially: transient 404s
            # from some restreamers should not cause a swap to a worse feed.
            recheck = status(original_url)
            if recheck != "ok" and not is_dead(recheck):
                results[original_url] = recheck
            elif recheck == "ok":
                results[original_url] = "ok"
        ordered: list[tuple[str, dict | None]] = [(original_url, None)]
        for cand in item.get("candidates", []):
            if cand["url"] != original_url and all(
                u != cand["url"] for u, _ in ordered
            ):
                ordered.append((cand["url"], cand))

        chosen_url = None
        chosen_cand = None
        # Prefer a verified working stream, even over a geo-blocked one.
        for url, cand in ordered:
            if results.get(url) == "ok":
                chosen_url, chosen_cand = url, cand
                break
        # No working alternate: keep the configured stream if it is
        # geo-blocked, otherwise use the first non-dead candidate.
        if chosen_url is None:
            for url, cand in ordered:
                if not is_dead(results.get(url, "unknown")):
                    chosen_url, chosen_cand = url, cand
                    break
        if chosen_url is None:
            chosen_url = original_url
            chosen_cand = None
            dead.append(item["name"])

        own_geo = bool(item.get("geo", False))
        if chosen_url != original_url:
            swapped += 1
            swapped_names.append(item["name"])
            assert chosen_cand is not None
            item["url"] = chosen_url
            item["source"] = chosen_cand["source"]
            item["source_id"] = chosen_cand["source_id"]
            item["quality"] = chosen_cand["quality"]
            if not item.get("logo") and chosen_cand.get("logo"):
                item["logo"] = chosen_cand["logo"]
            own_geo = bool(item.get("geo", False)) if item.get("geo_pinned") else bool(
                chosen_cand.get("geo", False)
            )

        state = results.get(chosen_url, "unknown")
        item["probe"] = state
        item["geo"] = bool(own_geo or is_geo_state(state))
        item["display_name"] = format_display_name(
            item["name"], item.get("country") or "us", item["geo"]
        )

    (DATA / "lineup.json").write_text(
        json.dumps(lineup, ensure_ascii=False, indent=1), "utf-8"
    )

    counts: dict[str, int] = {}
    for item in lineup:
        counts[item["probe"]] = counts.get(item["probe"], 0) + 1
    print(f"probed {len(urls)} unique stream URLs across {len(lineup)} channels")
    print(f"status counts: {counts}")
    print(f"geoblocked channels: {sum(1 for i in lineup if i.get('geo'))}")
    print(f"swapped {swapped} broken URLs for an alternate stream")
    if swapped_names:
        print(f"  swapped: {', '.join(swapped_names)}")
    if dead:
        print(f"no usable stream ({len(dead)}): {', '.join(dead)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
