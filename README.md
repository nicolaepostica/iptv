# IPTV

Country-based IPTV playlist builder. A single run of `main.py`:

1. downloads every per-country playlist from both sources below;
2. verifies each channel with `ffprobe` (in parallel), keeping only live ones;
3. merges live channels per country (dedup by exact stream URL) and overwrites
   `playlists/playlist_<country>.m3u8`;
4. writes one combined `playlists/playlist.m3u8` with all live channels.

Requires Python 3 (stdlib only) and `ffprobe` (part of FFmpeg) on `PATH`.

## Quick Start

```bash
# 1. Make sure ffprobe is installed (part of FFmpeg).
ffprobe -version

# 2. Build everything: download sources, ffprobe-check every channel,
#    keep only live ones (takes a while).
python3 main.py
```

Output:

- `playlists/playlist.m3u8` — all live channels, combined
- `playlists/playlist_<country>.m3u8` — one file per country

Fast test on a couple of countries:

```bash
python3 main.py --countries MD,RO
```

## Usage

```bash
# Full refresh (all countries, both sources — takes a while: ffprobe checks
# every channel).
python3 main.py

# Limit scope while testing.
python3 main.py --countries MD,RO --sources free-tv

# Tuning.
python3 main.py --workers 40 --timeout 25
```

Flags: `--workers` (parallel ffprobe checks, default 40), `--timeout`
(seconds per channel, default 25), `--countries` (comma-separated ISO codes),
`--sources` (`iptv-org,free-tv`), `--no-check` (skip verification, debug only).

Tests: `python3 -m unittest discover tests`.

## Sources

- [iptv-org/iptv](https://github.com/iptv-org/iptv)
- [free-tv/iptv](https://github.com/free-tv/iptv)
