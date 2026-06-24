#!/usr/bin/python3
"""Build country IPTV playlists from iptv-org and Free-TV, keeping only live channels.

A single run:
  1. downloads every per-country playlist from iptv-org/iptv and Free-TV/IPTV;
  2. verifies each channel with ffprobe (in parallel), keeping only live ones;
  3. merges live channels per country (dedup by exact stream URL), overwriting
     playlists/playlist_<country>.m3u8;
  4. writes one combined playlist.m3u8 at the repo root with all live channels.
"""

import argparse
import glob
import json
import logging
import os
import re
import ssl
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

log = logging.getLogger("iptv")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

IPTV_ORG_COUNTRIES_API = "https://iptv-org.github.io/api/countries.json"
IPTV_ORG_COUNTRY_M3U = "https://iptv-org.github.io/iptv/countries/{code}.m3u"
FREE_TV_CONTENTS_API = "https://api.github.com/repos/Free-TV/IPTV/contents/playlists"

# Free-TV filename slug -> ISO 3166-1 alpha-2 code. Used when iptv-org has no
# matching country and to give Free-TV channels a country code.
COUNTRY_CODES = {
    "albania": "AL",
    "andorra": "AD",
    "argentina": "AR",
    "armenia": "AM",
    "australia": "AU",
    "austria": "AT",
    "azerbaijan": "AZ",
    "belarus": "BY",
    "belgium": "BE",
    "bosnia_and_herzegovina": "BA",
    "brazil": "BR",
    "bulgaria": "BG",
    "canada": "CA",
    "chad": "TD",
    "chile": "CL",
    "china": "CN",
    "costa_rica": "CR",
    "croatia": "HR",
    "cyprus": "CY",
    "czech_republic": "CZ",
    "denmark": "DK",
    "dominican_republic": "DO",
    "egypt": "EG",
    "estonia": "EE",
    "faroe_islands": "FO",
    "finland": "FI",
    "france": "FR",
    "georgia": "GE",
    "germany": "DE",
    "greece": "GR",
    "greenland": "GL",
    "hong_kong": "HK",
    "hongkong": "HK",
    "hungary": "HU",
    "iceland": "IS",
    "india": "IN",
    "indonesia": "ID",
    "iran": "IR",
    "iraq": "IQ",
    "ireland": "IE",
    "israel": "IL",
    "italy": "IT",
    "japan": "JP",
    "korea": "KR",
    "kosovo": "XK",
    "latvia": "LV",
    "lithuania": "LT",
    "luxembourg": "LU",
    "macau": "MO",
    "malta": "MT",
    "mexico": "MX",
    "moldova": "MD",
    "monaco": "MC",
    "montenegro": "ME",
    "netherlands": "NL",
    "north_korea": "KP",
    "north_macedonia": "MK",
    "norway": "NO",
    "paraguay": "PY",
    "peru": "PE",
    "poland": "PL",
    "portugal": "PT",
    "qatar": "QA",
    "romania": "RO",
    "russia": "RU",
    "san_marino": "SM",
    "saudi_arabia": "SA",
    "serbia": "RS",
    "slovakia": "SK",
    "slovenia": "SI",
    "somalia": "SO",
    "spain": "ES",
    "spain_vod": "ES",
    "sweden": "SE",
    "switzerland": "CH",
    "taiwan": "TW",
    "trinidad": "TT",
    "turkey": "TR",
    "uk": "GB",
    "ukraine": "UA",
    "united_arab_emirates": "AE",
    "usa": "US",
    "usa_vod": "US",
    "venezuela": "VE",
}


@dataclass
class Channel:
    name: str
    url: str
    logo: str = ""
    tvg_id: str = ""
    group: str = ""
    country_code: str = ""


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------- #

_ATTR_RE_CACHE: dict = {}


def extract_attr(line, attr):
    """Return the value of a quoted m3u attribute (e.g. tvg-id) or None."""
    pattern = _ATTR_RE_CACHE.get(attr)
    if pattern is None:
        pattern = re.compile(re.escape(attr) + r'="([^"]*)"')
        _ATTR_RE_CACHE[attr] = pattern
    match = pattern.search(line)
    return match.group(1) if match else None


def parse_m3u(text, group=None, country_code=""):
    """Parse #EXTINF/URL pairs into Channel objects.

    ``group`` overrides the playlist's own group-title; when None the
    channel's group-title attribute is used.
    """
    channels = []
    pending = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending = line
        elif line.startswith("#"):
            continue
        elif pending is not None:
            name = pending.split(",", 1)[1].strip() if "," in pending else ""
            ch_group = group if group is not None else (
                extract_attr(pending, "group-title") or ""
            )
            channels.append(
                Channel(
                    name=name,
                    url=line,
                    logo=extract_attr(pending, "tvg-logo") or "",
                    tvg_id=extract_attr(pending, "tvg-id") or "",
                    group=ch_group,
                    country_code=country_code,
                )
            )
            pending = None
    return channels


def slugify_country(name):
    """Turn a display country name into a filename slug."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def dedup_by_url(channels):
    """Drop channels with an exact-duplicate stream URL, keeping the first."""
    seen = set()
    result = []
    for ch in channels:
        if ch.url in seen:
            continue
        seen.add(ch.url)
        result.append(ch)
    return result


def select_stale_files(existing_slugs, written_slugs, full_run):
    """Slugs whose per-country file should be removed after a run.

    On a full run, drop every country we no longer produce. On a partial
    (``--countries``) run, leave out-of-scope files untouched.
    """
    if not full_run:
        return set()
    return set(existing_slugs) - set(written_slugs)


def channel_to_m3u(channel):
    """Render a Channel as a two-line m3u block (EXTINF + URL)."""
    attrs = []
    if channel.tvg_id:
        attrs.append(f'tvg-id="{channel.tvg_id}"')
    attrs.append(f'tvg-name="{channel.name}"')
    if channel.logo:
        attrs.append(f'tvg-logo="{channel.logo}"')
    if channel.country_code:
        attrs.append(f'tvg-country="{channel.country_code}"')
    attrs.append(f'group-title="{channel.group}"')
    return f'#EXTINF:-1 {" ".join(attrs)},{channel.name}\n{channel.url}'


# --------------------------------------------------------------------------- #
# Network + ffprobe (integration; covered by smoke test)
# --------------------------------------------------------------------------- #


def _make_ssl_context():
    """Verifying SSL context, falling back to the system CA bundle.

    python.org builds ship without root certs until the user runs
    "Install Certificates.command"; load the OpenSSL bundle so verification
    still works instead of disabling it.
    """
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():
        for path in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
            if os.path.exists(path):
                ctx.load_verify_locations(path)
                break
    return ctx


SSL_CONTEXT = _make_ssl_context()


def http_get(url, timeout=30):
    """GET a URL and return decoded text, or None on any failure."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - network is best-effort
        log.warning("fetch failed %s: %s", url, exc)
        return None


def fetch_iptv_org_countries():
    """Return {CODE: display name} for every iptv-org country."""
    text = http_get(IPTV_ORG_COUNTRIES_API)
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return {c["code"].upper(): c["name"] for c in data if c.get("code")}


def fetch_free_tv_index():
    """Return [(slug, raw_url)] for every Free-TV per-country playlist file."""
    text = http_get(FREE_TV_CONTENTS_API)
    if not text:
        return []
    try:
        items = json.loads(text)
    except json.JSONDecodeError:
        return []
    index = []
    for item in items:
        name = item.get("name", "")
        if not (name.startswith("playlist_") and name.endswith(".m3u8")):
            continue
        slug = name[len("playlist_"):-len(".m3u8")]
        raw = item.get("download_url") or (
            "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlists/" + name
        )
        index.append((slug, raw))
    return index


def check_alive(url, timeout):
    """True if ffprobe can open the stream and finds a video/audio track."""
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-user_agent", USER_AGENT,
                "-rw_timeout", "12000000",
                "-i", url,
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0 and (
        "video" in proc.stdout or "audio" in proc.stdout
    )


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


@dataclass
class CountryBucket:
    code: str
    name: str
    channels: list = field(default_factory=list)


def gather(sources, only_codes=None):
    """Collect channels per country code from the requested sources."""
    buckets = {}
    iptv_names = fetch_iptv_org_countries() if "iptv-org" in sources else {}

    def bucket_for(code, name):
        code = code.upper()
        if code not in buckets:
            display = iptv_names.get(code) or name or code
            buckets[code] = CountryBucket(code=code, name=display)
        return buckets[code]

    if "iptv-org" in sources:
        codes = sorted(iptv_names)
        if only_codes:
            codes = [c for c in codes if c in only_codes]
        for code in codes:
            text = http_get(IPTV_ORG_COUNTRY_M3U.format(code=code.lower()))
            if not text:
                continue
            b = bucket_for(code, iptv_names.get(code, code))
            b.channels.extend(parse_m3u(text, group=b.name, country_code=code))
            log.debug("iptv-org %s: %d channels so far", code, len(b.channels))

    if "free-tv" in sources:
        for slug, raw_url in fetch_free_tv_index():
            code = COUNTRY_CODES.get(slug)
            if not code:
                continue
            if only_codes and code not in only_codes:
                continue
            text = http_get(raw_url)
            if not text:
                continue
            b = bucket_for(code, slug.replace("_", " ").title())
            b.channels.extend(parse_m3u(text, group=b.name, country_code=code))
            log.debug("free-tv %s (%s): %d channels so far", slug, code, len(b.channels))

    return buckets


def filter_alive(channels, workers, timeout):
    """Return only channels whose stream ffprobe can open."""
    alive = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(check_alive, ch.url, timeout): ch for ch in channels}
        for fut in as_completed(futures):
            if fut.result():
                alive.append(futures[fut])
    return alive


def write_playlist(path, channels):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#EXTM3U\n")
        for ch in channels:
            fh.write(channel_to_m3u(ch) + "\n")


def setup_logging(level=logging.INFO, log_file=None):
    """Send timestamped, level-prefixed logs to stderr (and optionally a file).

    Per-source fetch progress lives at DEBUG; the run's high-level milestones at
    INFO; recoverable network failures at WARNING.
    """
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=40,
                        help="parallel ffprobe checks (default 40)")
    parser.add_argument("--timeout", type=int, default=25,
                        help="ffprobe timeout per channel, seconds (default 25)")
    parser.add_argument("--countries", default="",
                        help="comma-separated ISO codes to limit scope (e.g. MD,RO)")
    parser.add_argument("--sources", default="iptv-org,free-tv",
                        help="comma-separated sources (default iptv-org,free-tv)")
    parser.add_argument("--no-check", action="store_true",
                        help="skip ffprobe verification (debug only)")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="logging verbosity (default INFO)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="shortcut for --log-level DEBUG")
    parser.add_argument("--log-file", default=None,
                        help="also append logs to this file")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else getattr(logging, args.log_level)
    setup_logging(level, args.log_file)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    only_codes = {c.strip().upper() for c in args.countries.split(",") if c.strip()} or None

    base_dir = os.path.dirname(os.path.abspath(__file__))
    playlists_dir = os.path.join(base_dir, "playlists")
    os.makedirs(playlists_dir, exist_ok=True)

    log.info("Fetching source playlists from %s...", ", ".join(sources))
    buckets = gather(sources, only_codes)
    total = sum(len(b.channels) for b in buckets.values())
    log.info("Collected %d channels across %d countries.", total, len(buckets))

    def country_file(slug):
        return os.path.join(playlists_dir, f"playlist_{slug}.m3u8")

    combined = []
    written_slugs = set()
    for code in sorted(buckets, key=lambda c: buckets[c].name.lower()):
        bucket = buckets[code]
        channels = dedup_by_url(bucket.channels)
        slug = slugify_country(bucket.name)
        if args.no_check:
            alive = channels
        else:
            log.info("Checking %s (%s): %d channels...", bucket.name, code, len(channels))
            alive = filter_alive(channels, args.workers, args.timeout)
        if not alive:
            # In-scope country with nothing live: drop any stale file for it.
            if os.path.exists(country_file(slug)):
                os.remove(country_file(slug))
                log.debug("removed stale playlist_%s.m3u8 (0 live)", slug)
            log.info("%s: 0 live, skipped", bucket.name)
            continue
        # Preserve source order (filter_alive completes out of order).
        order = {id(c): i for i, c in enumerate(channels)}
        alive.sort(key=lambda c: order[id(c)])
        write_playlist(country_file(slug), alive)
        written_slugs.add(slug)
        combined.extend(alive)
        log.info("%s: %d/%d live -> playlist_%s.m3u8",
                 bucket.name, len(alive), len(channels), slug)

    # Drop per-country files for countries we no longer produce (full run only).
    existing = {
        os.path.basename(p)[len("playlist_"):-len(".m3u8")]
        for p in glob.glob(os.path.join(playlists_dir, "playlist_*.m3u8"))
    }
    for slug in select_stale_files(existing, written_slugs, full_run=only_codes is None):
        os.remove(country_file(slug))
        log.info("removed stale playlist_%s.m3u8", slug)

    write_playlist(os.path.join(playlists_dir, "playlist.m3u8"), combined)
    log.info("Done. %d live channels in playlists/playlist.m3u8.", len(combined))


def run_all():
    """Entry point: build playlists for all countries."""
    sys.argv = ["iptv"]
    main()


def update():
    """Entry point: update playlists for US, GB, RO, RU, MD."""
    sys.argv = ["iptv", "--countries", "US,GB,RO,RU,MD"]
    main()


if __name__ == "__main__":
    main()
