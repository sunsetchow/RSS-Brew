#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from shared_utils import latest_run_stats, load_json, truncate_cn_note


def _score_line(a: Dict[str, Any]) -> str:
    line = f"- **Score**: {a.get('final_score', 0.0):.2f}"
    if a.get("scored_by") == "failed" or a.get("score_error"):
        line += " ⚠️ rule-only（LLM 打分失败，仅规则分）"
    return line


def _is_http_url(url: str) -> bool:
    u = (url or "").strip()
    if not u or any(ch.isspace() or ord(ch) < 32 or ch in "<>" for ch in u):
        return False
    try:
        p = urlparse(u)
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def _sanitize_link_url(url: str) -> str | None:
    u = (url or "").strip()
    if not _is_http_url(u):
        return None
    # Percent-encode parentheses so URLs cannot break out of Markdown [label](url).
    return u.replace("(", "%28").replace(")", "%29")


def _sanitize_md_text(text: str) -> str:
    flat = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", text or "")
    flat = re.sub(r"\s+", " ", flat).strip()
    # Escape raw HTML angle brackets/ampersands first so email Markdown renderer stays inert.
    flat = html.escape(flat, quote=False)
    # Replace Markdown-structural characters with fullwidth lookalikes so labels can
    # never break out of [label](url) links or trigger emphasis in either renderer.
    for ch, rep in (("\\", "＼"), ("[", "［"), ("]", "］"), ("*", "＊"), ("_", "＿"), ("`", "｀")):
        flat = flat.replace(ch, rep)
    return flat


def _also_covered_line(a: Dict[str, Any], max_links: int = 4) -> str | None:
    related = a.get("related_coverage")
    if not isinstance(related, list) or not related:
        return None

    rep_source = str(a.get("source") or "").strip().lower()
    entries: List[str] = []
    seen_urls: set[str] = set()
    valid_total = 0

    for item in related:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip()
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not src and not title:
            continue
        if url and url in seen_urls:
            continue
        if url:
            seen_urls.add(url)
        valid_total += 1
        if len(entries) >= max_links:
            continue

        flat_title = re.sub(r"\s+", " ", title).strip()
        short_title = flat_title if len(flat_title) <= 48 else flat_title[:47].rstrip() + "…"
        if src and src.lower() == rep_source:
            label = short_title or src
        else:
            flat_src = src[:28]
            label = f"{short_title} — {flat_src}" if short_title and flat_src else (short_title or flat_src)

        safe_label = _sanitize_md_text(label)
        safe_url = _sanitize_link_url(url)
        if safe_url:
            entries.append(f"[{safe_label}]({safe_url})")
        else:
            entries.append(safe_label)

    if not entries:
        return None
    suffix = f" (+{valid_total - len(entries)} more)" if valid_total > len(entries) else ""
    return f"- **延伸阅读**: {', '.join(entries)}{suffix}"


def _cluster_status_line(cluster_report: Dict[str, Any] | None) -> str | None:
    if not isinstance(cluster_report, dict) or not cluster_report:
        return None
    c_status = cluster_report.get("status", "unknown")
    c_merged = int(cluster_report.get("clusters_merged", 0) or 0)
    c_folded = int(cluster_report.get("articles_folded", 0) or 0)
    c_in = cluster_report.get("input_count")
    c_out = cluster_report.get("output_count")
    if isinstance(c_in, int) and isinstance(c_out, int):
        return f"- event_clusters: {c_merged} merged ({c_folded} folded, {c_in} -> {c_out}, status={c_status})"
    return f"- event_clusters: {c_merged} merged ({c_folded} folded, status={c_status})"


def build_digest(
    scored: List[Dict[str, Any]],
    deep_items: List[Dict[str, Any]],
    run_stats: Dict[str, Any],
    date_s: str,
    other_items: List[Dict[str, Any]] | None = None,
    cluster_report: Dict[str, Any] | None = None,
) -> str:
    if other_items is None:
        deep_urls = {x.get("url") for x in deep_items}
        others = [x for x in scored if x.get("url") not in deep_urls]
    else:
        others = other_items

    lines: List[str] = [
        f"# RSS Brew Daily Digest — {date_s}",
        "",
    ]

    if not scored:
        lines += [
            "## No new items today",
            "",
            "Pipeline still ran successfully.",
            "",
        ]
        g = run_stats.get("global", {}) if isinstance(run_stats, dict) else {}
        lines += [
            "### Run Stats",
            f"- total_entries: {g.get('total_entries', 0)}",
            f"- dedup: {g.get('dedup', 0)}",
            f"- old: {g.get('old', 0)}",
            f"- extract_fail: {g.get('extract_fail', 0)}",
            f"- fallback_used: {g.get('fallback_used', 0)}",
            f"- new: {g.get('new', 0)}",
        ]
        cl_empty = _cluster_status_line(cluster_report)
        if cl_empty:
            lines.append(cl_empty)
        return "\n".join(lines) + "\n"

    lines += ["## Deep Set", ""]
    for i, a in enumerate(deep_items, start=1):
        final_score = a.get("final_score", 0.0)
        title_d = str(a.get("title", "")).strip()
        url_d = str(a.get("url", "")).strip()
        heading_d = f"### {i}. [{title_d}]({url_d})" if title_d and url_d else f"### {i}. {title_d}"
        lines += [
            heading_d,
            _score_line(a),
            f"- **Category**: {a.get('category','other')}",
            f"- **Source**: {a.get('source','')}  ",
        ]
        also_d = _also_covered_line(a)
        if also_d:
            lines.append(also_d)
        lines += [
            f"- **English Summary**: {a.get('english_summary','')}",
            f"- **中文摘要**: {a.get('chinese_summary','')}",
        ]
        # --- UPDATED DEEP ANALYSIS CUTOFF ---
        # Changed from old legacy 'score >= 4' to new 'final_score >= 6.0'
        if isinstance(a.get("deep_analysis"), dict):
            d = a["deep_analysis"]
            lines.append("- **Deep Analysis**:")
            for b in (d.get("paragraph_summaries") or [])[:5]:
                lines.append(f"  - {b}")
            if d.get("underwater_insights"):
                lines.append(f"  - **Underwater Insights**: {d.get('underwater_insights')}")
            quotes = d.get("golden_quotes") or []
            if quotes:
                lines.append("  - **Golden Quotes**:")
                for q in quotes[:2]:
                    lines.append(f"    - \"{q}\"")
            takeaways = d.get("richard_takeaways") or []
            if takeaways:
                lines.append("  - **Takeaways for Richard**:")
                for t in takeaways[:3]:
                    lines.append(f"    - {t}")
        # Further Reading from enrichment
        web_context = (a.get("enrichment") or {}).get("web_context") or []
        if isinstance(web_context, list) and web_context:
            fr_lines: List[str] = []
            for w in web_context:
                if not isinstance(w, dict):
                    continue
                title_w = str(w.get("title", "")).strip()
                url_w = str(w.get("url", "")).strip()
                if title_w and _is_http_url(url_w):
                    fr_lines.append(f"  - [{title_w}]({url_w})")
                if len(fr_lines) >= 3:
                    break
            if fr_lines:
                lines.append("- **Further Reading**:")
                lines.extend(fr_lines)
        lines.append("")

    lines += ["## Other New Articles", ""]
    for a in others:
        note = truncate_cn_note((a.get("summary") or a.get("text") or ""), 160, 220)
        title = str(a.get("title", "")).strip()
        url = str(a.get("url", "")).strip()
        heading = f"### [{title}]({url})" if title and url else f"### {title}"
        lines += [
            heading,
            "",
            _score_line(a),
            f"- **Source**: {a.get('source','')}",
        ]
        also_o = _also_covered_line(a)
        if also_o:
            lines.append(also_o)
        lines += [
            f"- **Note**: {note}",
            "",
        ]

    g = run_stats.get("global", {}) if isinstance(run_stats, dict) else {}
    jev_ok = sum(1 for a in scored if a.get("scored_by") not in (None, "failed"))
    raw_input_count = (
        cluster_report.get("input_count")
        if isinstance(cluster_report, dict) and isinstance(cluster_report.get("input_count"), int)
        else None
    )
    lines += [
        "",
        "## Pipeline Status",
        f"- total_new_articles: {raw_input_count if raw_input_count is not None else len(scored)}",
    ]
    if raw_input_count is not None and raw_input_count != len(scored):
        lines.append(f"- surviving_events: {len(scored)}")
    lines += [
        f"- deep_set_count: {len(deep_items)}",
        f"- jev_scored: {jev_ok}/{len(scored)}",
        f"- total_entries_seen: {g.get('total_entries', 0)}",
        f"- dedup_hits: {g.get('dedup', 0)}",
        f"- extraction_fallback_used: {g.get('fallback_used', 0)}",
        f"- extraction_failures: {g.get('extract_fail', 0)}",
    ]
    cl_line = _cluster_status_line(cluster_report)
    if cl_line:
        lines.append(cl_line)
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="Write daily digest for RSS-Brew v2")
    ap.add_argument("--scored", required=True)
    ap.add_argument("--deep-set", required=True)
    ap.add_argument("--run-stats-dir", required=True)
    ap.add_argument("--other-set", required=False, help="optional explicit other-set.json (V2)")
    ap.add_argument("--cluster-report", required=False, help="optional event-clusters.json report")
    ap.add_argument("--output", required=False)
    ap.add_argument("--data-root", required=False)
    ap.add_argument("--date", required=False)
    args = ap.parse_args()

    scored = (load_json(Path(args.scored), {}) or {}).get("articles", []) or []
    deep_items = (load_json(Path(args.deep_set), {}) or {}).get("articles", []) or []
    other_items = None
    if args.other_set:
        other_items = (load_json(Path(args.other_set), {}) or {}).get("articles", []) or []
    cluster_report = None
    if args.cluster_report:
        try:
            loaded_cr = load_json(Path(args.cluster_report), {})
            if isinstance(loaded_cr, dict) and loaded_cr:
                cluster_report = loaded_cr
        except Exception as exc:
            print(f"[digest_writer] WARNING ignoring unreadable cluster report: {exc}", file=sys.stderr)
    run_stats = latest_run_stats(Path(args.run_stats_dir))

    date_s = args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    digest = build_digest(
        scored,
        deep_items,
        run_stats,
        date_s,
        other_items=other_items,
        cluster_report=cluster_report,
    )

    if args.output:
        out_path = Path(args.output)
    elif args.data_root:
        out_path = Path(args.data_root) / "digests" / f"daily-digest-{date_s}.md"
    else:
        raise SystemExit("Provide --output or --data-root")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(digest, encoding="utf-8")
    print(f"[digest] wrote {out_path}")


if __name__ == "__main__":
    main()
