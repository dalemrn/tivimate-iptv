# Standing rules and decisions

Curated live-TV IPTV playlist + matching XMLTV EPG for TiviMate (GitHub Pages:
`playlist.m3u`, `epg.xml`, `epg.xml.gz`, `index.html`). Scope: US, UK, CA, AU,
IE, NZ. Groups: News, Sports, Networks, Entertainment, Comedy, Movies, Kids,
Documentaries, Lifestyle, Music, PBS.

## Must keep

- Every channel must have a working live stream, a logo, and live EPG whose
  XMLTV id matches the playlist `tvg-id`. CI fails below 100% EPG coverage
  (`scripts/check_guide.py`) and `epg.py` fails on missing or stale guides.
  A guide only counts as fresh when a programme covers the current moment;
  future-only schedules (which show "No program" in TiviMate) are rejected.
  The grabber starts from the previous UTC day so evening US schedules remain
  covered when the build runs just after midnight UTC.
- Sports: only add T2, Pickleball TV, NFL Network, and the curated soccer
  channels (TUDN, UniMas, beIN SPORTS XTRA en Español, FIFA+) beyond the
  existing curated sports.
- Include TV Land content and Pluto TV Comedy (Canada) 24-hour Everybody Loves
  Raymond.
- Geo-blocked channels are kept and labelled `Name (Country, Geo-blocked)`.
  Prefer a working non-geo alternate only when no geo stream is needed.
- TNT: stable official WarnerMedia East feed without frequent pauses/buffering.
- ABC/CBS/NBC/Fox: actual live broadcast network streams, not local-news,
  affiliate-news, or local FAST channels. Unofficial network feeds are allowed
  (owner decision), with geo-block label if blocked.
- BBC Two (UK): regular BBC Two, never the signed/hearing-impaired variant.
  Non-geo preferred; the official geo-blocked feed is acceptable and pinned via
  `fallback: false`.
- Only public/legitimate sources; never add shared Xtream/Stalker credentials
  from random shares.

## Must exclude

- All radio/audio-only stations and streams. Preserve TV brands containing
  "Radio" via `TV_RADIO_BRAND_RE` (e.g. `Ici Radio-Canada Télé`).
- Per-channel `referrer` / `user_agent` streams (TiviMate cannot set per-channel
  headers), duplicates, local-only channels, closed/blocklisted channels, NSFW.
- VOD / Archive Watch entirely. Do not re-add VOD sections, credentials, or
  links to README, landing page, or scripts.

## Build and deployment

- Pipeline: `scripts/build.py` = fetch -> index -> resolve -> probe -> playlist
  -> epg -> site. `public/` and `data/` are generated and gitignored.
- Config lives in `config/lineup.yml`. A custom `url` overrides indexed
  candidates or supplies a direct candidate; `fallback: false` pins it so probe
  never swaps in another stream (used for ESPN, BBC Two, Fox, and NFL Network). A
  `pluto-roku://<cc>/<channel-id>` URL is resolved at build time to a fresh
  Pluto Roku-profile token (US or CA); the Roku profile is muxed (single TS
  rendition) and avoids the TiviMate freeze during Pluto's SSAI ad breaks.
  Tokens last about 24 hours, so the 6-hourly build refreshes them. TV Land
  Sitcoms, TV Land Drama, and Pluto TV Comedy (Canada) are pinned to Roku URLs.
  `guide_fallback` adds an extra EPG source after the normal guide candidates; `static:<label>` is a
  self-generated label block used to cover short-horizon or gapped guides
  without leaving TiviMate with "No program".
- Probe results and geo labels are sandbox-verified, not device-confirmed.
  403s may be datacenter-IP blocks; streams that probe OK may still buffer on
  the target TV. Verify on device with and without VPN when possible.
- Changes go through a PR; CI rebuilds and deploys GitHub Pages. After merge,
  use a fresh `workflow_dispatch` (not a rerun of an old run) to publish.
- Probe swaps broken URLs for alternates, keeps geo labels, and blocks
  audio-only HLS. EPG guide refs tolerate Plex prefix rotation by matching the
  unique `mjh:` suffix after the last `-`.

## Known limitations / open items

- Fox broadcast network: pinned MoveOnJoy `FOX_EAST` returns 403 from the build
  sandbox (labelled geo-blocked); no sandbox-working public Fox network feed is
  verified. Do not substitute Amagi Fox Local FAST news feeds.
- BBC Two (UK): official BBC `bbc_two_hd` HLS is geo-blocked from the sandbox
  (labelled geo-blocked, `fallback: false`); tested unofficial alternates are
  the sign-language variant and must not be used.
- Some channels may still buffer on the target device even when the sandbox
  probe reports OK; device-specific testing is still needed.
- Pluto TV Comedy (Canada) is CA-only; its playlist URL (and the TV Land channels'
  US Roku URLs) carry build-time refreshed tokens (valid ~24h). If a build is
  skipped for more than a day those channels will fail until the next build.
- CTV and CTV 2 Atlantic use the credential-free public `cammonitorplus` HLS
  relays and are pinned/labelled geo-blocked; they time out from the build
  sandbox. BNN Bloomberg was removed because its only public streams are DRM
  encrypted or shared-credential relays.
