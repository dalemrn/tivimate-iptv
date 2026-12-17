"""Shared helpers: paths, cached fetching, M3U parsing, name normalisation."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"
DATA = ROOT / "data"
PUBLIC = ROOT / "public"
CONFIG = ROOT / "config"

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

for _d in (CACHE, DATA, PUBLIC):
    _d.mkdir(parents=True, exist_ok=True)


def fetch(url: str, name: str, max_age_hours: float = 12.0) -> bytes:
    """Download a URL into .cache/<name>, reusing it while fresh."""
    dest = CACHE / name
    if dest.exists():
        age = (time.time() - dest.stat().st_mtime) / 3600
        if age < max_age_hours:
            return dest.read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read()
    dest.write_bytes(body)
    return body


def fetch_text(url: str, name: str, max_age_hours: float = 12.0) -> str:
    return fetch(url, name, max_age_hours).decode("utf-8", "replace")


def load_cache(name: str) -> str | None:
    p = CACHE / name
    return p.read_text("utf-8", "replace") if p.exists() else None


def load_json(name: str):
    return json.loads((CACHE / name).read_text("utf-8", "replace"))


ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')


def parse_m3u(text: str) -> list[dict]:
    """Parse an extended M3U into a list of entry dicts."""
    entries: list[dict] = []
    lines = text.splitlines()
    pending: dict | None = None
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict(ATTR_RE.findall(line))
            name = line.split(",", 1)[1].strip() if "," in line else ""
            pending = {
                "tvg_id": attrs.get("tvg-id", ""),
                "tvg_name": attrs.get("tvg-name", ""),
                "logo": attrs.get("tvg-logo", ""),
                "group_raw": attrs.get("group-title", ""),
                "name": name,
                "user_agent": "",
                "referrer": "",
            }
        elif line.startswith("#EXTVLCOPT:"):
            if pending is not None and "=" in line:
                key, _, value = line.split(":", 1)[1].partition("=")
                key = key.strip().lower()
                if key == "http-user-agent":
                    pending["user_agent"] = value.strip()
                elif key in ("http-referrer", "http-referer"):
                    pending["referrer"] = value.strip()
        elif line.startswith("#"):
            continue
        elif pending is not None:
            pending["url"] = line
            entries.append(pending)
            pending = None
    return entries


def base_id(tvg_id: str) -> str:
    """Strip the @FEED suffix iptv-org uses for duplicate feeds."""
    return tvg_id.split("@", 1)[0]


QUALITY_RE = re.compile(r"\((\d{3,4}p)\)")
TAG_RE = re.compile(r"\[[^\]]*\]")
MARK_RE = re.compile(r"[ⓎⓈⒼⓉⒻⓃ]")
UA_LIKE = re.compile(r"Mozilla|Safari|Chrome/\d|Gecko", re.I)
AUDIO_URL_RE = re.compile(
    r"\.(?:mp3|aac|m4a|ogg|oga|opus|flac|wav|wma)(?:$|[?#])", re.I
)
RADIO_NAME_RE = re.compile(
    r"(?:\bradio\b|\b\d{2,3}(?:\.\d)?\s*fm\b|\bfm\s*\d{2,3}(?:\.\d)?\b|\bam\s\d{3,4}\b)",
    re.I,
)
# TV brands that contain the word "radio" but are television channels.
TV_RADIO_BRAND_RE = re.compile(
    r"\bradio[- ]?(?:canada|t[eé]l[eé]|t[eé]l[eé]vision|tv)\b", re.I
)


def is_radio_entry(name: str, url: str = "", categories=None) -> bool:
    """True for radio/audio-only entries that should never enter the lineup."""
    cats = {str(c).lower() for c in (categories or [])}
    if cats & {"radio", "audio"}:
        return True
    if AUDIO_URL_RE.search(url or ""):
        return True
    text = name or ""
    return bool(RADIO_NAME_RE.search(text) and not TV_RADIO_BRAND_RE.search(text))


def clean_name(name: str) -> str:
    name = TAG_RE.sub("", name)
    name = QUALITY_RE.sub("", name)
    name = MARK_RE.sub("", name)
    return re.sub(r"\s+", " ", name).strip(" -")


def quality_of(name: str) -> str:
    m = QUALITY_RE.search(name)
    return m.group(1) if m else ""


def norm_name(name: str) -> str:
    s = name.lower()
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"\b(hd|sd|uhd|fhd|1080p|720p|576p|540p|480p|360p|4k)\b", " ", s)
    s = re.sub(r"\b(channel|network|television|tv)\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def country_of(tvg_id: str) -> str:
    """Best-effort country code from an iptv-org channel id."""
    m = re.search(r"\.([a-z]{2})(?:@|$)", tvg_id)
    return m.group(1) if m else ""


REGION_NAME = {
    "us": "US",
    "uk": "UK",
    "ca": "Canada",
    "au": "Australia",
    "ie": "Ireland",
    "nz": "New Zealand",
}
TRAILING_REGION_RE = re.compile(
    r"\s*\((?:US|USA|UK|Canada|Australia|Ireland|New Zealand)\)\s*$", re.I
)


def format_display_name(name: str, country: str, geo: bool) -> str:
    """Append the country + Geo-blocked marker when a channel needs a VPN."""
    if not geo:
        return name
    base = TRAILING_REGION_RE.sub("", name).rstrip()
    region = REGION_NAME.get((country or "us").lower(), (country or "us").upper())
    return f"{base} ({region}, Geo-blocked)"


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), "utf-8")


def read_yaml(path: Path):
    import yaml

    return yaml.safe_load(path.read_text("utf-8"))
