#!/usr/bin/env python3
"""Checks grabbed guides and assembles what gets published.

    stats          count a grabbed guide and write its <cc>.meta.json;
                   fails when the guide is empty, so it is never published
    carry-forward  for a country whose grab failed today, fetch the guide
                   that is already live so the site keeps serving it
    index          write index.json, the one file the app reads first

Standard library only.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timedelta, timezone
from pathlib import Path

USER_AGENT = "streamup-epg (+https://github.com/iariam/streamup-epg)"
INDEX_VERSION = 1
MAX_PUBLISHED_XML_BYTES = 20 * 1024 * 1024  # Below the server reader's 24 MiB limit.


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def xmltv_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parts = value.split()
    try:
        return datetime.strptime(f"{parts[0][:14]} {parts[1] if len(parts) > 1 else '+0000'}", "%Y%m%d%H%M%S %z")
    except (ValueError, IndexError):
        return None


def guide_stats(guide: Path) -> dict:
    channels = set()
    programmes = 0
    first = last = None
    with gzip.open(guide, "rb") as stream:
        for _, element in ElementTree.iterparse(stream, events=("end",)):
            if element.tag != "programme":
                continue
            start, stop = xmltv_time(element.get("start")), xmltv_time(element.get("stop"))
            if start and stop and stop > start and element.get("channel") and (element.findtext("title") or "").strip():
                programmes += 1
                channels.add(element.get("channel"))
                first = min(first, start) if first else start
                last = max(last, stop or start) if last else (stop or start)
            element.clear()
    return {
        "channels": len(channels),
        "programmes": programmes,
        "from": iso(first) if first else None,
        "until": iso(last) if last else None,
    }


def compact_guide(source: Path, destination: Path, now: datetime | None = None,
                  hours: int = 30, max_bytes: int = MAX_PUBLISHED_XML_BYTES) -> int:
    """Publish only useful schedule fields, with overlap across twice-daily runs."""
    now = now or datetime.now(timezone.utc)
    until = now + timedelta(hours=hours)
    size = programmes = 0
    try:
        with gzip.open(source, "rb") as stream, gzip.open(destination, "wb") as output:
            def write(text: str) -> None:
                nonlocal size
                data = text.encode("utf-8")
                size += len(data)
                if size > max_bytes:
                    raise ValueError("The compact guide exceeds the server reader's size budget.")
                output.write(data)

            write('<?xml version="1.0" encoding="UTF-8"?><tv>\n')
            for _, element in ElementTree.iterparse(stream, events=("end",)):
                if element.tag == "channel":
                    if element.get("id"):
                        channel = ElementTree.Element("channel", {"id": element.get("id")})
                        ElementTree.SubElement(channel, "display-name").text = (element.findtext("display-name") or element.get("id"))[:160]
                        write(ElementTree.tostring(channel, encoding="unicode") + "\n")
                    element.clear()
                elif element.tag == "programme":
                    start, stop = xmltv_time(element.get("start")), xmltv_time(element.get("stop"))
                    title = (element.findtext("title") or "").strip()
                    if start and stop and stop > start and stop > now and start < until and element.get("channel") and title:
                        programme = ElementTree.Element("programme", {
                            "channel": element.get("channel"),
                            "start": start.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
                            "stop": stop.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
                        })
                        ElementTree.SubElement(programme, "title").text = title[:300]
                        description = (element.findtext("desc") or "").strip()
                        if description:
                            ElementTree.SubElement(programme, "desc").text = description[:160]
                        write(ElementTree.tostring(programme, encoding="unicode") + "\n")
                        programmes += 1
                    element.clear()
            write("</tv>\n")
        return programmes
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def command_compact(args: argparse.Namespace) -> int:
    try:
        count = compact_guide(args.guide, args.out)
        print(f"Prepared {count} current/upcoming programmes in {args.out.name}.")
        return 0
    except (ElementTree.ParseError, OSError, EOFError, ValueError) as error:
        print(f"Could not prepare guide: {error}", file=sys.stderr)
        return 1


def command_stats(args: argparse.Namespace, now: datetime | None = None) -> int:
    country = args.country.upper()
    try:
        stats = guide_stats(args.guide)
    except (ElementTree.ParseError, OSError, EOFError) as error:
        # A grab cut short leaves a truncated file; never publish it.
        print(f"{country}: the guide is not readable XMLTV ({error}); not publishing it.", file=sys.stderr)
        return 1
    meta = {
        "country": country,
        "file": args.guide.name,
        "bytes": args.guide.stat().st_size,
        "updated": iso(datetime.now(timezone.utc)),
        **stats,
    }
    print(json.dumps(meta, indent=2))
    if stats["programmes"] < args.min_programmes:
        print(f"{country}: only {stats['programmes']} programmes; not publishing this guide.", file=sys.stderr)
        return 1
    if not stats["until"] or datetime.strptime(stats["until"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) <= (now or datetime.now(timezone.utc)):
        print(f"{country}: the guide is expired; not publishing it.", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return 0


def download(url: str, destination: Path) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            destination.write_bytes(response.read())
        return True
    except (urllib.error.URLError, OSError) as error:
        print(f"  could not fetch {url}: {error}", file=sys.stderr)
        destination.unlink(missing_ok=True)
        return False


def command_carry_forward(args: argparse.Namespace) -> int:
    config = json.loads(args.config.read_text(encoding="utf-8"))
    args.public.mkdir(parents=True, exist_ok=True)
    base = args.base_url.rstrip("/")
    for country in config["countries"]:
        code = country.lower()
        guide, meta = args.public / f"{code}.xml.gz", args.public / f"{code}.meta.json"
        if guide.exists() and meta.exists():
            continue
        print(f"{country.upper()}: no fresh guide from this run; keeping the published one.")
        kept = download(f"{base}/{guide.name}", guide) and download(f"{base}/{meta.name}", meta)
        if not kept:
            guide.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
    return 0


def command_index(args: argparse.Namespace) -> int:
    guides = []
    for meta_path in sorted(args.public.glob("*.meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if (args.public / meta["file"]).exists():
            guides.append(meta)
    if not guides:
        print("No guides to publish.", file=sys.stderr)
        return 1
    index = {"version": INDEX_VERSION, "updated": iso(datetime.now(timezone.utc)), "guides": guides}
    (args.public / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(index, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    compact = commands.add_parser("compact")
    compact.add_argument("--guide", type=Path, required=True)
    compact.add_argument("--out", type=Path, required=True)
    compact.set_defaults(run=command_compact)

    stats = commands.add_parser("stats")
    stats.add_argument("--country", required=True)
    stats.add_argument("--guide", type=Path, required=True)
    stats.add_argument("--out", type=Path, required=True)
    stats.add_argument("--min-programmes", type=int, default=1)
    stats.set_defaults(run=command_stats)

    carry = commands.add_parser("carry-forward")
    carry.add_argument("--config", type=Path, default=Path("config.json"))
    carry.add_argument("--public", type=Path, default=Path("public"))
    carry.add_argument("--base-url", required=True)
    carry.set_defaults(run=command_carry_forward)

    index = commands.add_parser("index")
    index.add_argument("--public", type=Path, default=Path("public"))
    index.set_defaults(run=command_index)

    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
