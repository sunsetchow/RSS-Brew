"""Unit tests for core_pipeline GUID-first dedup, tracking-param canonicalization, and source health."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core_pipeline as cp


LONG_DESC = (
    "A realistic feed summary paragraph exceeding eighty characters so fallback "
    "extraction succeeds deterministically without any outbound HTTP requests."
)


def _rss_item(guid: str | None, link: str, title: str, pub: str) -> str:
    g = f'<guid isPermaLink="false">{guid}</guid>' if guid is not None else ""
    return f"<item>{g}<link>{link}</link><title>{title}</title><pubDate>{pub}</pubDate><description>{LONG_DESC}</description></item>"


def test_canonicalize_url_strips_extended_tracking_params() -> None:
    raw = "https://aihot.news/items/abc?utm_source=x&band_rank=3&aihot_actor=u1&spm=2&keep=1#frag"
    assert cp.canonicalize_url(raw) == "https://aihot.news/items/abc?keep=1"


def test_normalize_dedup_preserves_guid_keys_and_url_keys() -> None:
    url = "https://example.com/post?utm_campaign=a&id=7"
    canon = cp.canonicalize_url(url)
    url_hash = cp.hash_url(canon)
    guid_key = cp.hash_guid("FeedA", "post-42")

    idx, meta, mig = cp.normalize_dedup_and_metadata(
        {url_hash: url, guid_key: url},
        {url_hash: {"title": "Post 42", "source": "FeedA"}},
    )

    assert idx[url_hash] == canon
    assert idx[guid_key] == canon
    assert mig["legacy_index_entries"] == 0
    assert mig["canonicalized_existing_urls"] == 2
    assert meta[url_hash]["title"] == "Post 42"


def test_guid_dedup_persistence_scoping_and_source_health(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cp, "extract_text", lambda url, **kw: None)

    now_str = format_datetime(datetime.now(timezone.utc) - timedelta(minutes=5))
    old_str = format_datetime(datetime.now(timezone.utc) - timedelta(days=30))

    feed_a1 = tmp_path / "a1.xml"
    feed_a1.write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>A</title>'
        f'{_rss_item("12345", "https://a.example/v1?band_rank=2", "Alpha", now_str)}'
        f'{_rss_item("12345", "https://a.example/v2-new-slug", "Alpha Relinked", now_str)}'
        f"</channel></rss>",
        encoding="utf-8",
    )
    feed_b1 = tmp_path / "b1.xml"
    feed_b1.write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>B</title>'
        f'{_rss_item("12345", "https://b.example/post", "Beta", now_str)}'
        f"</channel></rss>",
        encoding="utf-8",
    )
    feed_empty = tmp_path / "empty.xml"
    feed_empty.write_text(
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>',
        encoding="utf-8",
    )
    feed_old = tmp_path / "old.xml"
    feed_old.write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>Old</title>'
        f'{_rss_item("old-1", "https://old.example/1", "Old Post", old_str)}'
        f"</channel></rss>",
        encoding="utf-8",
    )

    sources1 = tmp_path / "sources1.yaml"
    sources1.write_text(
        f'sources:\n'
        f'  - name: "FeedA"\n    url: "{feed_a1}"\n'
        f'  - name: "FeedB"\n    url: "{feed_b1}"\n'
        f'  - name: "FeedEmpty"\n    url: "{feed_empty}"\n'
        f'  - name: "FeedOld"\n    url: "{feed_old}"\n',
        encoding="utf-8",
    )
    dedup = tmp_path / "dedup.json"
    meta = tmp_path / "meta.json"
    out1 = tmp_path / "out1.json"
    stats1_dir = tmp_path / "stats1"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "core_pipeline.py",
            "--sources", str(sources1),
            "--dedup", str(dedup),
            "--metadata", str(meta),
            "--output", str(out1),
            "--run-stats-dir", str(stats1_dir),
            "--hours", "24",
        ],
    )
    cp.main()
    stdout1 = capsys.readouterr().out
    assert "[source_health] WARNING FeedEmpty:" in stdout1
    assert "[source_health] WARNING FeedOld:" not in stdout1

    s1 = json.loads(stdout1.split("RSS-Brew stats:", 1)[1])
    assert s1["global"]["guid_dedup"] == 1
    assert s1["global"]["new"] == 2
    assert s1["by_source"]["FeedEmpty"]["feed_status"] == "empty"
    assert s1["by_source"]["FeedEmpty"]["latest_published"] is None
    assert s1["by_source"]["FeedOld"]["feed_status"] == "ok"
    assert s1["by_source"]["FeedOld"]["latest_published"] is not None

    # Run 2: completely new URLs & titles, same GUIDs -> caught by persisted guid: keys
    feed_a2 = tmp_path / "a2.xml"
    feed_a2.write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>A</title>'
        f'{_rss_item("12345", "https://a.example/v3-brand-new", "Alpha Day2", now_str)}'
        f"</channel></rss>",
        encoding="utf-8",
    )
    feed_b2 = tmp_path / "b2.xml"
    feed_b2.write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>B</title>'
        f'{_rss_item("12345", "https://b.example/v2-brand-new", "Beta Day2", now_str)}'
        f"</channel></rss>",
        encoding="utf-8",
    )
    sources2 = tmp_path / "sources2.yaml"
    sources2.write_text(
        f'sources:\n'
        f'  - name: "FeedA"\n    url: "{feed_a2}"\n'
        f'  - name: "FeedB"\n    url: "{feed_b2}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "core_pipeline.py",
            "--sources", str(sources2),
            "--dedup", str(dedup),
            "--metadata", str(meta),
            "--output", str(tmp_path / "out2.json"),
            "--run-stats-dir", str(tmp_path / "stats2"),
            "--hours", "24",
        ],
    )
    cp.main()
    stdout2 = capsys.readouterr().out
    s2 = json.loads(stdout2.split("RSS-Brew stats:", 1)[1])
    assert s2["global"]["migration"]["legacy_index_entries"] == 0
    assert s2["global"]["guid_dedup"] == 2
    assert s2["global"]["new"] == 0
