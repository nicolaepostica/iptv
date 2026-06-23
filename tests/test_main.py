import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import (
    Channel,
    channel_to_m3u,
    dedup_by_url,
    extract_attr,
    parse_m3u,
    select_stale_files,
    slugify_country,
)


class ExtractAttrTests(unittest.TestCase):
    def test_reads_quoted_attribute(self):
        line = '#EXTINF:-1 tvg-id="Moldova1.md" tvg-logo="http://x/l.png",Moldova 1'
        self.assertEqual(extract_attr(line, "tvg-id"), "Moldova1.md")

    def test_reads_group_title_with_spaces(self):
        line = '#EXTINF:-1 group-title="News HD",Some Channel'
        self.assertEqual(extract_attr(line, "group-title"), "News HD")

    def test_missing_attribute_returns_none(self):
        line = '#EXTINF:-1 tvg-id="x",Name'
        self.assertIsNone(extract_attr(line, "tvg-logo"))


class ParseM3uTests(unittest.TestCase):
    def test_parses_extinf_and_url(self):
        text = (
            "#EXTM3U\n"
            '#EXTINF:-1 tvg-id="M1.md" tvg-logo="http://x/l.png",Moldova 1\n'
            "http://stream/one\n"
        )
        channels = parse_m3u(text, group="Moldova", country_code="MD")
        self.assertEqual(len(channels), 1)
        ch = channels[0]
        self.assertEqual(ch.name, "Moldova 1")
        self.assertEqual(ch.url, "http://stream/one")
        self.assertEqual(ch.tvg_id, "M1.md")
        self.assertEqual(ch.logo, "http://x/l.png")
        self.assertEqual(ch.group, "Moldova")
        self.assertEqual(ch.country_code, "MD")

    def test_skips_entries_without_url(self):
        text = "#EXTM3U\n#EXTINF:-1,No Url\n#EXTINF:-1,Has Url\nhttp://stream/two\n"
        channels = parse_m3u(text, group="X")
        self.assertEqual([c.name for c in channels], ["Has Url"])

    def test_ignores_comment_lines_between_entries(self):
        text = (
            "#EXTM3U\n"
            "#EXTINF:-1,Chan A\n"
            "#EXTVLCOPT:http-user-agent=Mozilla\n"
            "http://stream/a\n"
        )
        channels = parse_m3u(text, group="X")
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0].url, "http://stream/a")


class SlugifyCountryTests(unittest.TestCase):
    def test_lowercases_and_underscores_spaces(self):
        self.assertEqual(slugify_country("United Kingdom"), "united_kingdom")

    def test_strips_punctuation(self):
        self.assertEqual(
            slugify_country("Bosnia and Herzegovina"), "bosnia_and_herzegovina"
        )


class DedupByUrlTests(unittest.TestCase):
    def test_drops_exact_duplicate_urls_keeping_first(self):
        a = Channel(name="A", url="http://s/1", group="X")
        b = Channel(name="B", url="http://s/1", group="X")
        c = Channel(name="C", url="http://s/2", group="X")
        result = dedup_by_url([a, b, c])
        self.assertEqual([ch.name for ch in result], ["A", "C"])


class ChannelToM3uTests(unittest.TestCase):
    def test_renders_two_line_block_with_country_group(self):
        ch = Channel(
            name="Moldova 1",
            url="http://stream/one",
            logo="http://x/l.png",
            tvg_id="M1.md",
            group="Moldova",
            country_code="MD",
        )
        block = channel_to_m3u(ch)
        self.assertEqual(
            block,
            '#EXTINF:-1 tvg-id="M1.md" tvg-name="Moldova 1" '
            'tvg-logo="http://x/l.png" tvg-country="MD" '
            'group-title="Moldova",Moldova 1\n'
            "http://stream/one",
        )

    def test_omits_empty_attributes(self):
        ch = Channel(name="Plain", url="http://s/p", group="Spain")
        block = channel_to_m3u(ch)
        self.assertEqual(
            block,
            '#EXTINF:-1 tvg-name="Plain" group-title="Spain",Plain\nhttp://s/p',
        )


class SelectStaleFilesTests(unittest.TestCase):
    def test_full_run_removes_unwritten_slugs(self):
        existing = {"moldova", "romania", "spain"}
        written = {"moldova", "romania"}
        self.assertEqual(
            select_stale_files(existing, written, full_run=True), {"spain"}
        )

    def test_partial_run_keeps_out_of_scope_files(self):
        existing = {"moldova", "romania", "spain"}
        written = {"moldova"}
        self.assertEqual(
            select_stale_files(existing, written, full_run=False), set()
        )


if __name__ == "__main__":
    unittest.main()
