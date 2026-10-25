#!/usr/bin/env python3
"""Deep-set full-text fetch + TypeSafe Jev re-score.

Implements the strict two-stage semantics (decided 2026-10-25): teaser-stage
Jev scores only filter "worth opening"; the day's deep set (5 articles) is
re-scored on full text before analysis and digest generation.

Fetch order per article:
1. Tavily Extract API (TAVILY_API_KEY from env, else ~/.openclaw/.env)
2. Direct HTTP + trafilatura extraction
3. Fallback: keep the teaser score, mark fulltext_source=fallback_teaser

Reuses scoring_questions.build_state and phase_jev_score.score_one so the
judgment wording and normalization stay in one place. Failed Jev calls keep
the teaser score and record the error — never silently dropped.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib import error as url_error
from urllib import request as url_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trafilatura

from phase_jev_score import score_one
from scoring_questions import MAX_CONTENT_CHARS
from shared_utils import load_json, write_json
from tavily_client import _load_api_key

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def tavily_extract(url: str, timeout: int = 30) -> Optional[str]:
    key = _load_api_key()
    if not key:
        return None
    import json as _json

    body = _json.dumps({"urls": [url]}).encode("utf-8")
    req = url_request.Request(
        "https://api.tavily.com/extract",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with url_request.urlopen(req, timeout=timeout) as resp:
            payload = _json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    results = payload.get("results") or []
    for item in results:
        if isinstance(item, dict) and item.get("url") == url:
            raw = (item.get("raw_content") or "").strip()
            if raw:
                return raw
    # Tavily sometimes returns the content even when url echo differs.
    for item in results:
        if isinstance(item, dict):
            raw = (item.get("raw_content") or "").strip()
            if raw:
                return raw
    return None


def direct_extract(url: str, timeout: int = 30) -> Optional[str]:
    try:
        req = url_request.Request(url, headers={"User-Agent": USER_AGENT})
        with url_request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except (url_error.URLError, url_error.HTTPError, ValueError, OSError):
        return None
    if not html:
        return None
    text = trafilatura.extract(html, include_comments=False, favor_recall=True)
    return (text or "").strip() or None


def fetch_fulltext(url: str, timeout: int) -> tuple[Optional[str], str]:
    got = tavily_extract(url, timeout=timeout)
    if got:
        return got, "tavily"
    got = direct_extract(url, timeout=timeout)
    if got:
        return got, "direct"
    return None, "fallback_teaser"


def rescore_one(
    article: Dict[str, Any],
    client: Any,
    model: str,
    max_chars: int,
    timeout: int,
) -> Dict[str, Any]:
    out = dict(article)
    url = article.get("url", "")
    fulltext, source = fetch_fulltext(url, timeout=timeout)
    out["fulltext_source"] = source

    if source == "fallback_teaser" or not fulltext:
        out["fulltext_chars"] = 0
        out["rescore"] = "skipped_no_fulltext"
        return out

    out["teaser_model_score"] = article.get("model_score") or article.get("final_score")
    out["teaser_jev_dimensions"] = article.get("jev_dimensions")
    try:
        scored = score_one({**article, "text": fulltext}, client, model, max_chars=max_chars)
        scored["fulltext_source"] = source
        scored["fulltext_chars"] = len(fulltext)
        scored["rescore"] = "ok"
        return scored
    except Exception as exc:  # keep teaser score, surface the error
        out["rescore"] = f"failed: {str(exc)[:200]}"
        return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch deep-set full text and re-score with Jev")
    ap.add_argument("--input", required=True, help="deep-set.json (dict with articles)")
    ap.add_argument("--output", required=True)
    ap.add_argument("--model", default="jev-latest")
    ap.add_argument("--max-chars", type=int, default=9000)
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()

    if not os.environ.get("TYPESAFE_API_KEY"):
        print("[deepset_rescore] TYPESAFE_API_KEY missing; source .env first", file=sys.stderr)
        sys.exit(2)

    payload = load_json(Path(args.input), default=None)
    if payload is None:
        print(f"[deepset_rescore] input not found: {args.input}", file=sys.stderr)
        sys.exit(2)
    articles: List[Dict[str, Any]] = payload.get("articles", []) if isinstance(payload, dict) else payload

    from typesafe_sdk import TypeSafeClient

    results: List[Dict[str, Any]] = []
    with TypeSafeClient() as client:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {
                ex.submit(rescore_one, a, client, args.model, args.max_chars, args.timeout): a
                for a in articles
            }
            for fut in as_completed(futs):
                src = futs[fut]
                try:
                    results.append(fut.result())
                except Exception as exc:  # total failure: keep article, mark it
                    row = dict(src)
                    row["rescore"] = f"failed: {str(exc)[:200]}"
                    row["fulltext_source"] = "fallback_teaser"
                    results.append(row)
                    print(f"[deepset_rescore] FAIL {src.get('url', '?')}: {exc}", file=sys.stderr)

    # Keep original deep-set order (by teaser rank) rather than re-sorting.
    order = {a.get("url"): i for i, a in enumerate(articles)}
    results.sort(key=lambda x: order.get(x.get("url"), 10**9))

    ok = sum(1 for r in results if r.get("rescore") == "ok")
    skipped = sum(1 for r in results if r.get("rescore") == "skipped_no_fulltext")
    failed = len(results) - ok - skipped

    out_payload = dict(payload) if isinstance(payload, dict) else {}
    out_payload.update(
        {
            "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "article_count": len(results),
            "articles": results,
            "rescore_ok": ok,
            "rescore_skipped_no_fulltext": skipped,
            "rescore_failed": failed,
            "max_chars": args.max_chars,
        }
    )
    write_json(Path(args.output), out_payload)
    print(
        f"[deepset_rescore] rescored {ok}/{len(results)} "
        f"(no_fulltext {skipped}, failed {failed}) -> {args.output}"
    )


if __name__ == "__main__":
    main()
