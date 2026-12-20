#!/usr/bin/env python3
"""Probe an OPML podcast subscription list and emit a current-state JSON report.

Usage (from the rss-brew skill root):
    ./venv/bin/python scripts/probe_podcast_opml.py /path/to/file.opml [--output report.json] [--days 30]

Read-only: fetches feeds and one transcript URL per feed; writes only --output.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import statistics
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import feedparser

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126 Safari/537.36"
)


def load_opml(path):
    root = ET.parse(path).getroot()
    feeds, skipped, seen = [], [], set()
    for outline in root.iter("outline"):
        typ = (outline.get("type") or "").lower()
        url = (outline.get("xmlUrl") or "").strip()
        if not url or typ not in ("", "rss"):
            continue
        name = (outline.get("text") or outline.get("title") or url).strip()
        if not re.match(r"^https?://", url, re.I):
            skipped.append({"name": name, "xmlUrl": url, "reason": "not http(s)"})
            continue
        if url in seen:
            continue
        seen.add(url)
        feeds.append({"name": name, "url": url})
    return feeds, skipped


def fetch(url, timeout=25, max_bytes=8_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.headers.get("content-type", ""), resp.read(max_bytes)


def strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def duration_seconds(value):
    if value is None:
        return None
    value = str(value).strip()
    try:
        if ":" in value:
            total = 0
            for part in value.split(":"):
                total = total * 60 + int(float(part))
            return total
        return int(float(value))
    except ValueError:
        return None


def entry_date(entry):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime(*parsed[:6], tzinfo=timezone.utc)


def probe_feed(feed, days):
    out = {"name": feed["name"], "url": feed["url"]}
    try:
        status, content_type, data = fetch(feed["url"])
        out.update(http=status, content_type=content_type, bytes=len(data))
        parsed = feedparser.parse(data)
        out["feed_title"] = parsed.feed.get("title")
        out["bozo"] = bool(parsed.bozo)
        entries = parsed.entries or []
        out["entries"] = len(entries)
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        recent_dates = [entry_date(e) for e in entries[:60]]
        out["entries_last_n_days"] = sum(1 for d in recent_dates if d and d >= cutoff)
        out["latest_published"] = entries[0].get("published") if entries else None

        recent = entries[:20]
        out["last20"] = {
            "transcript_entries": sum(1 for e in recent if e.get("podcast_transcript")),
            "chapter_entries": sum(1 for e in recent if e.get("podcast_chapters")),
        }
        ids = [e.get("id") for e in recent if e.get("id")]
        links = [e.get("link") for e in recent if e.get("link")]
        out["ids"] = {
            "n": len(recent),
            "with_id": len(ids),
            "unique_ids": len(set(ids)),
            "with_link": len(links),
            "unique_links": len(set(links)),
        }

        durations = [duration_seconds(e.get("itunes_duration")) for e in entries[:10]]
        durations = [d for d in durations if d]
        summaries = [len(strip_html(e.get("summary", ""))) for e in entries[:10]]
        out["median_duration_sec"] = round(statistics.median(durations)) if durations else None
        out["median_summary_chars"] = round(statistics.median(summaries)) if summaries else None

        rows = []
        for e in entries[:5]:
            rows.append(
                {
                    "title": (e.get("title") or "")[:140],
                    "published": e.get("published") or e.get("updated"),
                    "duration_sec": duration_seconds(e.get("itunes_duration")),
                    "summary_chars": len(strip_html(e.get("summary", ""))),
                    "transcript": e.get("podcast_transcript") or None,
                    "chapters": bool(e.get("podcast_chapters")),
                    "link": e.get("link"),
                }
            )
        out["recent"] = rows

        for e in entries[:5]:
            transcripts = e.get("podcast_transcript")
            if not transcripts:
                continue
            t = transcripts[0] if isinstance(transcripts, list) else transcripts
            turl = t.get("href") or t.get("url")
            if not turl:
                continue
            try:
                st, ct, body = fetch(turl, timeout=20, max_bytes=20000)
                out["transcript_probe"] = {
                    "url": turl,
                    "http": st,
                    "content_type": ct,
                    "head": body[:80].decode("utf-8", "replace"),
                }
            except Exception as exc:  # noqa: BLE001
                out["transcript_probe"] = {
                    "url": turl,
                    "error": f"{type(exc).__name__}: {exc}"[:200],
                }
            break
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("opml", help="Path to the OPML file")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--output", "-o", help="Write JSON report here (default: stdout)")
    args = parser.parse_args()

    feeds, skipped = load_opml(args.opml)
    with ThreadPoolExecutor(max_workers=min(12, max(1, len(feeds)))) as pool:
        results = list(pool.map(lambda f: probe_feed(f, args.days), feeds))
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "days": args.days,
        "feeds": results,
        "skipped": skipped,
    }
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {args.output} ({len(feeds)} feeds, {len(skipped)} skipped)")
    else:
        print(text)


if __name__ == "__main__":
    main()
