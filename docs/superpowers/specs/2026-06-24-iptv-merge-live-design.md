# IPTV: merge live channels from two sources

Date: 2026-06-24

## Goal

Rewrite `update_playlist.py` so a single run:

1. Downloads all current per-country playlists from **iptv-org/iptv** and **Free-TV/IPTV**.
2. Verifies every channel with `ffprobe` (parallel), keeping only live ones.
3. Merges live channels per country (dedup by exact stream URL), overwriting
   `playlists/playlist_<country>.m3u8`.
4. Writes one combined `playlist.m3u8` at the repo root with all live channels.

Single Python file, stdlib only (`urllib`), plus the already-installed `ffprobe`.

## Sources & country enumeration

- **iptv-org**: country list from `https://iptv-org.github.io/api/countries.json`
  (code + name); for each code fetch
  `https://iptv-org.github.io/iptv/countries/<cc>.m3u` (skip 404 / empty).
- **Free-TV**: list the `playlists/` folder via the GitHub Contents API, fetch
  each `playlist_<country>.m3u8` raw. Map the filename country -> ISO code via
  `COUNTRY_CODES`.
- **Unified key**: ISO country code + display name. Output filename is the
  country slug (`playlist_moldova.m3u8`); `group-title` = display name;
  `tvg-country` = code.

## Verification (per project memory)

`ffprobe -v error -user_agent <UA> -rw_timeout 12000000 -i <url> \
  -show_entries stream=codec_type -of csv=p=0` — alive if exit 0 and output
contains `video`/`audio`.

- `ThreadPoolExecutor`, default 40 workers, 25 s per-process timeout (CLI flags).
- Progress logging; each country file is written as soon as its checks finish,
  so a crash mid-run does not lose completed countries.

## Merge, dedup, output

- Within a country, collect live channels from both sources, **dedup by exact
  stream URL** (first wins; order iptv-org -> Free-TV).
- Overwrite `playlists/playlist_<country>.m3u8` for countries with >=1 live
  channel; remove stale per-country files with no live channels.
- Root `playlist.m3u8` contains all live channels grouped by country.
- Header: plain `#EXTM3U` (no heavy `x-tvg-url`; EPG mapping is out of scope).

## CLI flags

`--workers`, `--timeout`, `--countries cc,cc` (limit scope for testing),
`--sources iptv-org,free-tv`.

## Out of scope (YAGNI)

EPG regeneration, logo re-hosting, cross-run result cache.

## Testable pure functions (TDD)

- `extract_attr(extinf_line, attr)` — read a `tvg-*`/`group-title` attribute.
- `parse_m3u(text)` — `#EXTINF` + URL lines -> list of `Channel`.
- `slugify_country(name)` — display name -> filename slug.
- `dedup_by_url(channels)` — drop exact duplicate URLs, keep order.
- `channel_to_m3u(channel)` — `Channel` -> two-line m3u block.

Network fetch and `ffprobe` checks are structured around these and covered by a
small-scope smoke test (1-2 countries), not unit tests.
