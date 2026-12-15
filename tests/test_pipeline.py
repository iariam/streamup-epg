"""Run from the streamup-epg folder: python3 -m unittest discover tests"""

import argparse
import gzip
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_channels  # noqa: E402
import guide_tools  # noqa: E402

CHANNELS = [
    {"id": "News.us", "country": "US", "is_nsfw": False, "closed": None},
    {"id": "Movies.us", "country": "US", "is_nsfw": False, "closed": None},
    {"id": "Gone.us", "country": "US", "is_nsfw": False, "closed": "2020-01-01"},
    {"id": "Adult.us", "country": "US", "is_nsfw": True, "closed": None},
    {"id": "Tele.mx", "country": "MX", "is_nsfw": False, "closed": None},
]
STREAMS = [
    {"channel": "News.us", "feed": "East", "url": "https://a.example/east.m3u8"},
    {"channel": "News.us", "feed": "West", "url": "https://a.example/west.m3u8"},
    {"channel": "News.us", "feed": "HD", "url": "https://a.example/hd.m3u8"},
    {"channel": "Movies.us", "feed": "SD", "url": "http://a.example/movies.m3u8"},
    {"channel": "Movies.us", "feed": "Radio", "url": "rtmp://a.example/movies"},
    {"channel": "Gone.us", "feed": "SD", "url": "https://a.example/gone.m3u8"},
    {"channel": "Adult.us", "feed": "SD", "url": "https://a.example/adult.m3u8"},
    {"channel": "Tele.mx", "feed": "SD", "url": "https://a.example/tele.m3u8"},
    {"channel": None, "feed": None, "url": "https://a.example/unknown.m3u8"},
]
FEEDS = [
    {"channel": "News.us", "id": "East", "timezones": ["America/New_York"], "languages": ["eng"]},
    {"channel": "News.us", "id": "HD", "timezones": ["America/New_York"], "languages": ["eng"]},
    {"channel": "News.us", "id": "West", "timezones": ["America/Los_Angeles"], "languages": ["eng"]},
    {"channel": "Movies.us", "id": "SD", "timezones": ["America/New_York"], "languages": ["eng"]},
]


def guide(channel, feed, site, site_id, lang="en", name=None):
    return {"channel": channel, "feed": feed, "site": site, "site_id": site_id, "lang": lang, "site_name": name or channel}


GUIDES = [
    guide("News.us", "East", "bulk.example", "news&east", name='News "East"'),
    guide("News.us", "East", "small.example", "n-e"),
    guide("News.us", "East", "broken.example", "x"),
    guide("Movies.us", "SD", "bulk.example", "movies"),
    guide("Movies.us", "SD", "espanol.example", "peliculas", lang="es"),
    guide("Tele.mx", "SD", "espanol.example", "tele", lang="es"),
    guide(None, None, "bulk.example", "orphan"),
]


def select(country="US", excluded=("broken.example",), prefer=(), languages=()):
    ids = build_channels.app_channel_ids(CHANNELS, STREAMS)
    return build_channels.select_sources(country, ids, GUIDES, FEEDS, set(excluded), list(prefer), list(languages))


class BuildChannelsTests(unittest.TestCase):
    def test_site_status_table_flags_everything_that_is_not_green(self):
        table = (
            '<tr><td><a href="sites/good.example">good.example</a></td><td align="right">3</td>'
            '<td align="center">🟢</td><td></td></tr>\n'
            '<tr><td><a href="sites/bad.example">bad.example</a></td><td align="right">9</td>'
            '<td align="center">🔴</td><td>https://example.com/issue</td></tr>\n'
            '<tr><td><a href="sites/slow.example">slow.example</a></td><td align="right">9</td>'
            '<td align="center">🟡</td><td></td></tr>\n'
        )
        status = build_channels.site_status(table)
        self.assertEqual(set(status), {"good.example", "bad.example", "slow.example"})
        self.assertEqual(build_channels.working_sites(status), {"good.example"})

    def test_a_site_the_grabber_does_not_have_is_never_used(self):
        # iptv-org's API can name a site added after the grabber's pin; the
        # pinned grabber stops on it, so it must not reach the channel list.
        ids = build_channels.app_channel_ids(CHANNELS, STREAMS)
        rows = GUIDES + [guide("Movies.us", "SD", "new.example", "m")]
        entries, summary = build_channels.select_sources(
            "US", ids, rows, FEEDS, set(), ["new.example"], [], available={"bulk.example", "small.example"}
        )
        self.assertNotIn("new.example", {entry["site"] for entry in entries})
        self.assertNotIn("broken.example", {entry["site"] for entry in entries})
        self.assertEqual({e["xmltv_id"]: e["site"] for e in entries}["Movies.us@SD"], "bulk.example")
        self.assertEqual(summary["with_guide"], 3)

    def test_lineup_matches_what_the_app_shows(self):
        ids = build_channels.app_channel_ids(CHANNELS, STREAMS)
        self.assertEqual(
            set(ids),
            {("News.us", "East"), ("News.us", "West"), ("News.us", "HD"), ("Movies.us", "SD"), ("Tele.mx", "SD")},
        )

    def test_each_row_gets_one_source_keyed_by_the_app_channel_id(self):
        entries, summary = select()
        by_id = {entry["xmltv_id"]: entry for entry in entries}
        self.assertEqual(len(by_id), len(entries))
        self.assertEqual(set(by_id), {"News.us@East", "News.us@HD", "Movies.us@SD"})
        # The site covering the most rows wins; a broken site is never used.
        self.assertEqual(by_id["News.us@East"]["site"], "bulk.example")
        self.assertEqual(by_id["Movies.us@SD"]["site"], "bulk.example")
        self.assertEqual(summary["lineup"], 4)
        self.assertEqual(summary["with_guide"], 3)

    def test_sibling_feed_stands_in_only_within_the_same_timezone(self):
        entries, summary = select()
        by_id = {entry["xmltv_id"]: entry for entry in entries}
        self.assertEqual(by_id["News.us@HD"]["site_id"], "news&east")
        self.assertNotIn("News.us@West", by_id)
        self.assertEqual(summary["own_feed"], 2)
        self.assertEqual(summary["sibling_feed"], 1)

    def test_language_and_site_preferences_override_coverage(self):
        entries, _ = select(languages=["es"])
        self.assertEqual({e["xmltv_id"]: e["site"] for e in entries}["Movies.us@SD"], "espanol.example")
        entries, _ = select(prefer=["small.example"])
        self.assertEqual({e["xmltv_id"]: e["site"] for e in entries}["News.us@East"], "small.example")

    def test_default_language_is_the_countrys_dominant_one(self):
        _, summary = select(country="MX")
        self.assertEqual(summary["languages"], ["es"])

    def test_channel_list_is_valid_xml_the_grabber_can_read(self):
        entries, _ = select()
        root = ElementTree.fromstring(build_channels.channels_xml(entries))
        east = next(node for node in root if node.get("xmltv_id") == "News.us@East")
        self.assertEqual(east.get("site_id"), "news&east")
        self.assertEqual(east.text, 'News "East"')
        self.assertEqual(set(east.keys()), {"site", "lang", "xmltv_id", "site_id"})


GUIDE_XML = """<?xml version="1.0" encoding="UTF-8" ?><tv date="20261013">
<channel id="News.us@East"><display-name>News</display-name></channel>
<channel id="Movies.us@SD"><display-name>Movies</display-name></channel>
<programme start="20261013000000 +0000" stop="20261013010000 +0000" channel="News.us@East"><title lang="en">Morning</title></programme>
<programme start="20261013010000 +0000" stop="20261013023000 +0000" channel="News.us@East"><title lang="en">Noon</title></programme>
</tv>
"""


class GuideToolsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.public = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def write_guide(self, name, xml):
        path = self.public / name
        with gzip.open(path, "wb") as stream:
            stream.write(xml.encode("utf-8"))
        return path

    def test_stats_count_only_channels_that_have_programmes(self):
        stats = guide_tools.guide_stats(self.write_guide("us.xml.gz", GUIDE_XML))
        self.assertEqual(stats["channels"], 1)
        self.assertEqual(stats["programmes"], 2)
        self.assertEqual(stats["from"], "2026-10-13T00:00:00Z")
        self.assertEqual(stats["until"], "2026-10-13T02:30:00Z")

    def test_empty_guide_is_refused_and_leaves_no_meta(self):
        empty = self.write_guide("us.xml.gz", '<?xml version="1.0"?><tv><channel id="a"/></tv>')
        out = self.public / "us.meta.json"
        args = argparse.Namespace(country="us", guide=empty, out=out, min_programmes=1)
        self.assertEqual(guide_tools.command_stats(args), 1)
        self.assertFalse(out.exists())

    def test_truncated_guide_is_refused(self):
        cut_short = self.write_guide("us.xml.gz", GUIDE_XML.replace("</tv>", ""))
        out = self.public / "us.meta.json"
        args = argparse.Namespace(country="us", guide=cut_short, out=out, min_programmes=1)
        self.assertEqual(guide_tools.command_stats(args), 1)
        self.assertFalse(out.exists())

    def test_index_lists_guides_whose_file_is_present(self):
        guide_path = self.write_guide("us.xml.gz", GUIDE_XML)
        args = argparse.Namespace(country="us", guide=guide_path, out=self.public / "us.meta.json", min_programmes=1)
        self.assertEqual(guide_tools.command_stats(args, now=datetime(2026, 10, 13, tzinfo=timezone.utc)), 0)
        (self.public / "ca.meta.json").write_text(json.dumps({"country": "CA", "file": "ca.xml.gz"}))

        self.assertEqual(guide_tools.command_index(argparse.Namespace(public=self.public)), 0)
        index = json.loads((self.public / "index.json").read_text())
        self.assertEqual(index["version"], 1)
        self.assertEqual([entry["country"] for entry in index["guides"]], ["US"])
        self.assertEqual(index["guides"][0]["file"], "us.xml.gz")
        self.assertEqual(index["guides"][0]["programmes"], 2)

    def test_expired_guide_is_not_published_as_fresh(self):
        guide_path = self.write_guide("us.xml.gz", GUIDE_XML)
        out = self.public / "us.meta.json"
        args = argparse.Namespace(country="us", guide=guide_path, out=out, min_programmes=1)
        self.assertEqual(guide_tools.command_stats(args, now=datetime(2026, 10, 14, tzinfo=timezone.utc)), 1)
        self.assertFalse(out.exists())

    def test_compact_preserves_live_schedules_and_xml_entities(self):
        raw = GUIDE_XML.replace("Morning</title>", "News &amp; Weather</title><desc>" + "x" * 500 + "</desc>")
        source = self.write_guide("raw.xml.gz", raw)
        out = self.public / "us.xml.gz"
        now = datetime(2026, 10, 13, 0, 30, tzinfo=timezone.utc)
        self.assertEqual(guide_tools.compact_guide(source, out, now=now), 2)
        with gzip.open(out, "rb") as stream:
            root = ElementTree.parse(stream).getroot()
        first = root.find("programme")
        self.assertEqual(first.get("channel"), "News.us@East")
        self.assertEqual(first.findtext("title"), "News & Weather")
        self.assertEqual(len(first.findtext("desc")), 160)
        expired = self.public / "expired.xml.gz"
        self.assertEqual(guide_tools.compact_guide(source, expired, now=datetime(2026, 10, 14, tzinfo=timezone.utc)), 0)

    def test_compact_refuses_oversize_output_without_leaving_partial_file(self):
        source = self.write_guide("raw.xml.gz", GUIDE_XML)
        out = self.public / "us.xml.gz"
        with self.assertRaises(ValueError):
            guide_tools.compact_guide(source, out, now=datetime(2026, 10, 13, tzinfo=timezone.utc), max_bytes=100)
        self.assertFalse(out.exists())

    def test_index_fails_when_there_is_nothing_to_publish(self):
        self.assertEqual(guide_tools.command_index(argparse.Namespace(public=self.public)), 1)
        self.assertFalse((self.public / "index.json").exists())

    def test_carry_forward_tolerates_a_site_that_has_never_published(self):
        config = self.public / "config.json"
        config.write_text(json.dumps({"countries": ["US"]}))
        args = argparse.Namespace(config=config, public=self.public, base_url="http://127.0.0.1:9/never")
        self.assertEqual(guide_tools.command_carry_forward(args), 0)
        self.assertFalse((self.public / "us.xml.gz").exists())
        self.assertFalse((self.public / "us.meta.json").exists())


if __name__ == "__main__":
    unittest.main()
