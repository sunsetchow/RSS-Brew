#!/usr/bin/env python3
"""Phase-C alternative: score articles with TypeSafe Jev.

Jev makes the judgments (5 dimension Scores + 1 aggregator Noul); this script
holds the decision logic: normalize levels to 0..1, sum to model_score 0..5,
take the conservative (min) dimension confidence. Failed API calls are kept
as errors, never defaulted to a score.

Output is field-compatible with phase_model_score.py for downstream
rank/distribute: score, model_score, confidence (+ jev_* extras).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shared_utils import load_json, write_json

from scoring_questions import (
    AGGREGATOR_QUESTION_ID,
    DIMENSION_IDS,
    build_state,
    jev_questions,
)

from typesafe_sdk import TypeSafeClient


def score_one(article: Dict[str, Any], client: TypeSafeClient, model: str, max_chars: int | None = None) -> Dict[str, Any]:
    state = build_state(article, max_chars) if max_chars else build_state(article)
    resp = client.system_one(state=state, questions=jev_questions(), model=model)

    dims: Dict[str, float] = {}
    confs: List[float] = []
    for qid in DIMENSION_IDS:
        ans = resp.scores[qid]
        pos = float(ans.score)  # may fall between levels
        dims[qid] = round(max(0.0, min(pos / 4.0, 1.0)), 3)
        if ans.confidence is not None:
            confs.append(float(ans.confidence))

    total = sum(dims[qid] for qid in DIMENSION_IDS)
    agg = resp.nouls[AGGREGATOR_QUESTION_ID].noul

    out = dict(article)
    out.update(
        {
            "model_score": round(total, 3),
            "score": int(round(total)),
            "confidence": round(min(confs), 3) if confs else 0.5,
            "jev_dimensions": dims,
            "jev_aggregator_probability": round(float(agg), 3),
            "score_reason": None,  # generated text stays with the LLM path (deep set only)
            "plus_tags": [],
            "minus_tags": [],
            "evidence": [],
            "scored_by": resp.model,
        }
    )
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Score RSS-Brew articles with TypeSafe Jev")
    ap.add_argument("--input", required=True, help="new-articles.json (dict or list)")
    ap.add_argument("--output", required=True, help="scored-articles.json")
    ap.add_argument("--model", default="jev-latest", help="Jev model id or alias")
    ap.add_argument("--limit", type=int, default=0, help="Score only the first N (debug)")
    ap.add_argument("--workers", type=int, default=4, help="Concurrent requests")
    args = ap.parse_args()

    if not os.environ.get("TYPESAFE_API_KEY"):
        print("[phase_jev_score] TYPESAFE_API_KEY missing; source .env first", file=sys.stderr)
        sys.exit(2)

    data = load_json(Path(args.input), default=None)
    if data is None:
        print(f"[phase_jev_score] input not found: {args.input}", file=sys.stderr)
        sys.exit(2)
    articles = data["articles"] if isinstance(data, dict) else data
    if args.limit:
        articles = articles[: args.limit]

    scored: List[Dict[str, Any]] = []
    failed = 0
    with TypeSafeClient() as client:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(score_one, a, client, args.model): a for a in articles}
            for fut in as_completed(futs):
                src = futs[fut]
                try:
                    scored.append(fut.result())
                except Exception as exc:  # surface as error, never as an answer
                    failed += 1
                    row = dict(src)
                    row["score_error"] = str(exc)[:300]
                    row["scored_by"] = "failed"
                    scored.append(row)
                    print(f"[phase_jev_score] FAIL {src.get('url', '?')}: {exc}", file=sys.stderr)

    scored.sort(key=lambda x: x.get("model_score", -1), reverse=True)
    write_json(
        Path(args.output),
        {
            "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "article_count": len(scored),
            "articles": scored,
            "jev_failed": failed,
            "model": args.model,
        },
    )
    print(f"[phase_jev_score] scored {len(scored) - failed}/{len(scored)} -> {args.output}")


if __name__ == "__main__":
    main()
