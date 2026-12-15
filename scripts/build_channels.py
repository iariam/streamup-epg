#!/usr/bin/env python3
"""Builds the channel lists the iptv-org grabber reads, one file per country.

Each list names exactly the channels StreamUp's built-in Live TV shows for
that country (the same rules as LiveTVService.fetchCatalog in the app), and
pairs every one of them with a single guide source from iptv-org's
guides.json. The grabber writes programmes under the `xmltv_id` given here,
which is the app's own channel id (`Channel.cc@Feed`), so the app joins the
guide to its lineup with a plain dictionary lookup.

Standard library only: it runs on a stock GitHub runner and on a Mac.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

API_BASE = "https://iptv-org.github.io/api"
SITES_MD_URL = "https://raw.githubusercontent.com/iptv-org/epg/master/SITES.md"
USER_AGENT = "streamup-epg (+https://github.com/iariam/streamup-epg)"

SITE_ROW = re.compile(r'<a href="sites/([^"]+)">.*?<td align="center">(.*?)</td>')


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def load_api(name: str, api_dir: Path | None) -> list:
    if api_dir is not None:
        return json.loads((api_dir / f"{name}.json").read_text(encoding="utf-8"))
    return json.loads(fetch(f"{API_BASE}/{name}.json"))


def site_status(sites_md: str) -> dict[str, str]:
    """Every site the grabber has, with its status mark from SITES.md."""
    return {site: status.strip() for site, status in SITE_ROW.findall(sites_md)}


def working_sites(status: dict[str, str]) -> set[str]:
    """Sites the grabber has and marks as working.

    This is an allowlist, not a blocklist: iptv-org's API follows the grabber's
    latest code, so it can name a site the pinned grabber doesn't have yet, and
    one channel on such a site stops the whole grab.
    """
    return {site for site, mark in status.items() if mark == "🟢"}


def app_channel_ids(channels: list, streams: list) -> dict[tuple[str, str | None], str]:
    """(channel, feed) -> country for every row the app's built-in lineup shows."""
    country = {
        c["id"]: c["country"]
        for c in channels
        if not c.get("is_nsfw") and c.get("closed") is None
    }
    ids: dict[tuple[str, str | None], str] = {}
    for stream in streams:
        channel = stream.get("channel")
        if channel not in country:
            continue
        if not str(stream.get("url", "")).lower().startswith(("http://", "https://")):
            continue
        ids[(channel, stream.get("feed") or None)] = country[channel]
    return ids


def xmltv_id(channel: str, feed: str | None) -> str:
    return f"{channel}@{feed}" if feed else channel


def candidates_for(
    channel: str,
    feed: str | None,
    guides_by_channel: dict[str, list],
    feeds: dict[tuple[str, str], dict],
    excluded: set[str],
) -> tuple[list, bool]:
    """Guide rows usable for one lineup row, and whether they are for its own feed.

    When a feed has no guide of its own, a sibling feed's guide stands in only
    if both share the same timezones and languages — SD and HD of one channel,
    never East for West.
    """
    rows = [r for r in guides_by_channel.get(channel, ()) if r["site"] not in excluded]
    exact = [r for r in rows if (r.get("feed") or None) == feed]
    if exact:
        return exact, True

    own = feeds.get((channel, feed)) if feed else None
    if own is None:
        return [], False

    def same_schedule(row: dict) -> bool:
        sibling = feeds.get((channel, row.get("feed")))
        return (
            sibling is not None
            and set(sibling.get("timezones", ())) == set(own.get("timezones", ()))
            and set(sibling.get("languages", ())) == set(own.get("languages", ()))
        )

    return [r for r in rows if same_schedule(r)], False


def select_sources(
    country: str,
    ids: dict[tuple[str, str | None], str],
    guides: list,
    feeds_list: list,
    excluded: set[str],
    prefer_sites: list[str],
    languages: list[str],
    available: set[str] | None = None,
) -> tuple[list[dict], dict]:
    """One guide source per lineup row of `country`, plus a summary.

    `available` names the sites the grabber can run; None means every site.
    """
    guides_by_channel: dict[str, list] = collections.defaultdict(list)
    for row in guides:
        if not (row.get("channel") and row.get("site") and row.get("site_id")):
            continue
        if available is not None and row["site"] not in available:
            continue
        guides_by_channel[row["channel"]].append(row)
    feeds = {(f["channel"], f["id"]): f for f in feeds_list}

    rows = [key for key, value in ids.items() if value == country]
    pool = {}
    coverage: collections.Counter = collections.Counter()
    language_tally: collections.Counter = collections.Counter()
    for channel, feed in rows:
        found, exact = candidates_for(channel, feed, guides_by_channel, feeds, excluded)
        if not found:
            continue
        pool[(channel, feed)] = (found, exact)
        coverage.update({r["site"] for r in found})
        language_tally.update(r.get("lang") or "" for r in found)

    # Without an explicit choice, a country's guide language is whichever one
    # most of its listings are written in.
    preferred_languages = languages or [lang for lang, _ in language_tally.most_common(1)]
    site_preference = {site: index for index, site in enumerate(prefer_sites)}

    def rank(row: dict) -> tuple:
        language = row.get("lang") or ""
        return (
            site_preference.get(row["site"], len(site_preference)),
            preferred_languages.index(language) if language in preferred_languages else len(preferred_languages),
            -coverage[row["site"]],
            row["site"],
            row["site_id"],
        )

    selected = []
    exact_count = 0
    for (channel, feed), (found, exact) in pool.items():
        best = min(found, key=rank)
        exact_count += exact
        selected.append(
            {
                "site": best["site"],
                "site_id": best["site_id"],
                "lang": best.get("lang") or "en",
                "xmltv_id": xmltv_id(channel, feed),
                "name": best.get("site_name") or channel,
            }
        )

    by_site = collections.Counter(entry["site"] for entry in selected)
    summary = {
        "country": country,
        "lineup": len(rows),
        "with_guide": len(selected),
        "own_feed": exact_count,
        "sibling_feed": len(selected) - exact_count,
        "languages": preferred_languages,
        "sites": dict(by_site.most_common()),
    }
    return interleaved(selected), summary


def interleaved(entries: list[dict]) -> list[dict]:
    """Round-robin across sites, so concurrent requests spread over hosts."""
    queues: dict[str, collections.deque] = collections.defaultdict(collections.deque)
    for entry in sorted(entries, key=lambda e: (e["site"], e["xmltv_id"])):
        queues[entry["site"]].append(entry)
    ordered = []
    while queues:
        for site in sorted(queues):
            ordered.append(queues[site].popleft())
            if not queues[site]:
                del queues[site]
    return ordered


def channels_xml(entries: list[dict]) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<channels>"]
    for entry in entries:
        lines.append(
            "  <channel site={site} lang={lang} xmltv_id={xmltv_id} site_id={site_id}>{name}</channel>".format(
                site=quoteattr(entry["site"]),
                lang=quoteattr(entry["lang"]),
                xmltv_id=quoteattr(entry["xmltv_id"]),
                site_id=quoteattr(entry["site_id"]),
                name=escape(entry["name"]),
            )
        )
    lines.append("</channels>")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--out", type=Path, default=Path("build"))
    parser.add_argument("--country", help="Build one country instead of every configured one")
    parser.add_argument("--api-dir", type=Path, help="Read the iptv-org API from saved JSON files")
    parser.add_argument("--sites-md", type=Path, help="A local copy of the grabber's SITES.md")
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    countries = [args.country] if args.country else config["countries"]
    countries = [code.upper() for code in countries]

    excluded = set(config.get("exclude_sites", []))
    status: dict[str, str] = {}
    try:
        sites_md = args.sites_md.read_text(encoding="utf-8") if args.sites_md else fetch(SITES_MD_URL).decode("utf-8")
        status = site_status(sites_md)
        if not status:
            print("SITES.md has no site table; keeping every site.", file=sys.stderr)
    except OSError as error:
        # Local runs only: the workflow always passes the grabber's own copy.
        print(f"Site status unavailable ({error}); keeping every site.", file=sys.stderr)
    available = working_sites(status) if status else None
    if available is not None:
        broken = sorted(set(status) - available)
        print(f"Skipping sites the grabber reports as broken: {broken or 'none'}", file=sys.stderr)

    channels = load_api("channels", args.api_dir)
    streams = load_api("streams", args.api_dir)
    guides = load_api("guides", args.api_dir)
    feeds = load_api("feeds", args.api_dir)
    ids = app_channel_ids(channels, streams)
    if status:
        unknown = sorted({row["site"] for row in guides if row.get("site")} - set(status))
        if unknown:
            print(f"Skipping sites newer than this grabber (move its pin to use them): {unknown}", file=sys.stderr)

    args.out.mkdir(parents=True, exist_ok=True)
    summaries = []
    for country in countries:
        entries, summary = select_sources(
            country,
            ids,
            guides,
            feeds,
            excluded,
            config.get("prefer_sites", []),
            config.get("languages", {}).get(country, []),
            available,
        )
        (args.out / f"{country.lower()}.channels.xml").write_text(channels_xml(entries), encoding="utf-8")
        summaries.append(summary)

    print(json.dumps(summaries, indent=2, ensure_ascii=False))
    if any(summary["with_guide"] == 0 for summary in summaries):
        print("A configured country has no channels with a guide source.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
