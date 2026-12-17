# TiviMate IPTV

A curated IPTV playlist and matching XMLTV guide for TiviMate, rebuilt nightly by
GitHub Actions and published to GitHub Pages.

- **Scope:** US, UK, Canada, Australia, Ireland, New Zealand
- **Size:** 266 channels across 11 groups
- **Groups:** News, Sports, Networks, Entertainment, Comedy, Movies, Kids, Documentaries, Lifestyle, Music, PBS
- **No radio:** audio-only and radio stations are filtered out

## Outputs (GitHub Pages)

| File | What it is |
| --- | --- |
| `playlist.m3u` | M3U playlist for TiviMate |
| `epg.xml` | XMLTV guide matching the playlist `tvg-id`s |
| `epg.xml.gz` | Gzipped guide (use this URL in TiviMate) |
| `index.html` | Landing page with the URLs |

## Video on Demand (optional)

TiviMate's native **Movies** and **Series** tabs require an Xtream Codes source;
M3U playlists only expose live-style entries. For free, legal VOD, use
[Archive Watch](https://archivewatch.org/), which streams public-domain films
and TV hosted on the Internet Archive. Add it as a **separate** Xtream Codes
playlist in TiviMate:

- **Server:** `https://archivewatch-pulse.benwilkoff.workers.dev`
- **Username:** `archivewatch`
- **Password:** `archivewatch`

These credentials are published publicly by Archive Watch for its own free
catalogue. Alternatively add its combined VOD/live M3U as a second playlist:
`https://archivewatch.org/feeds/archivewatch.m3u` (flat list, not native
Movies/Series tabs). VOD is kept separate from this repo's live playlist and
EPG; no live playlist entries are audio-only or radio.

## How it works

```
scripts/fetch.py    download upstream playlists, iptv-org API data, MJH metadata
scripts/index.py    build a normalised channel index with guide + header metadata
scripts/resolve.py  apply config/lineup.yml and pick the best stream + guide source
scripts/probe.py    deep-verify HLS/TS streams, swap broken feeds, label geo blocks
scripts/playlist.py write public/playlist.m3u
scripts/epg.py      grab guide data (iptv-org/epg), merge MJH XMLTV, apply PBS Kids shifts
scripts/landing.py  write public/index.html
scripts/build.py    run everything
```

### Curation

Edit `config/lineup.yml`. Each entry is `{ name, id }` plus optional `stream`
(regex selecting a feed when an id has several), `url`, `quality`, `geo`,
`logo`, `guide` (source override) and `tvg_id` (override the generated id).

### Guide sources

1. **MJH XMLTV** (`https://i.mjh.nz/...`): Pluto, Samsung, Roku, Plex, AU and NZ
   regional guides — downloaded directly.
2. **iptv-org grabber** (`tvguide.com`, `ontvtonight.com`, `tvpassport.com`,
   `freeview.co.uk`, `sky.com`, ...). Every channel carries an ordered fallback
   list; rounds retry failures against the next source.
3. **Local shifts**: the PBS Kids Mountain/Pacific/Alaska feeds reuse the
   Eastern/Central schedule shifted by +2/+3/+5 hours.

### Filters

- Streams that need a custom `referrer` or `user_agent` are excluded (TiviMate
  cannot set per-channel headers).
- Radio stations and audio-only streams are excluded by name, URL extension and
  stream/variant probing.
- Closed channels and iptv-org blocklist entries are excluded.
- Geo-blocked streams are **kept** and labelled with their country, e.g.
  `Sky News (UK, Geo-blocked)` — the target device uses a VPN.
- `Not 24/7` streams are deprioritised, not excluded.

## Local build

```bash
pip install pyyaml
git clone --depth 1 https://github.com/iptv-org/epg.git .grabber
(cd .grabber && npm install)
python3 scripts/build.py
```

Useful flags: `--no-fetch` (reuse cached upstream data), `--no-epg` (playlist only).

## Deploying

1. Push this repo to GitHub.
2. Settings → Pages → Source: **GitHub Actions**.
3. The workflow runs on push, on demand, and nightly at 06:17 UTC.

Then in TiviMate add the playlist URL
`https://<user>.github.io/<repo>/playlist.m3u` and the EPG URL
`https://<user>.github.io/<repo>/epg.xml.gz`.
