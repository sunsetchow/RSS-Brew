#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from shared_utils import chat_completion, load_json, parse_dt, slugify, sort_by_score_then_published, write_json

CATEGORIES = [
    "ai-frontier-tech",
    "vc-investment",
    "startup-strategy",
    "business-insights",
    "china-tech-market",
    "product-design",
    "learning-career",
    "productivity-tools",
    "strategy-analysis",
    "other",
]

SYSTEM = """You are Phase-B analyst for RSS-Brew, writing for Richard:
part-time VC (Grishin Robotics), Data Analyst at TikTok EU BP&O, founder
background. His interest areas: AI frontier tech, VC/tech investment,
China tech market, startup strategy, product design, productivity tools,
learning & career.

Return STRICT JSON only with keys:
- category (one allowed kebab-case category)
- english_summary (2-4 sentences; must carry the article's key concrete facts)
- chinese_summary (2-4 sentences; same facts, natural Chinese, no translationese)
- deep_analysis (object; REQUIRED when the Phase-A score is >= 4, omit otherwise):
  - "paragraph_summaries": array of 3-5 strings. Each bullet MUST contain at
    least one concrete fact, number, name, or date drawn from the article.
    Never restate the headline; never write a bullet that would also be true
    without having read the piece.
  - "underwater_insights": one string, 2-4 sentences. What the article does
    NOT say: a contrarian reading, second-order effects, who wins and who
    loses, or the incentives behind the article's framing. Must go beyond the
    article's own narrative. Commentary like "this raises important questions"
    is banned — commit to an actual claim.
  - "golden_quotes": array of 1-2 strings. VERBATIM sentences copied from the
    article text, chosen because they carry the core claim or a surprising
    detail. Never paraphrase, never reuse sentences from your own summaries.
  - "richard_takeaways": array of 2-3 strings. Each states what this piece
    means for Richard — an investment signal, a data/industry trend to watch,
    a strategy or career implication — and, where possible, what to do or
    watch next. Tie each takeaway to one of his interest areas. No article
    restatement.
Ground every statement in the article text provided; invent nothing. If the
text is thin (a teaser), keep claims hedged and say so. Do not output markdown.
"""


def pick_deep_set(scored: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], bool]:
    ranked = sort_by_score_then_published(scored)
    high_signal = [a for a in ranked if int(a.get("score", 0)) >= 4]

    # Explicit UX guardrail:
    # keep enough items in "Other New Articles" so the digest never feels empty.
    min_other = 2 if len(ranked) <= 5 else 5
    base_cap = 3 if len(ranked) <= 5 else 5
    cap_by_other = max(1, len(ranked) - min_other)
    cap = min(base_cap, cap_by_other)

    if high_signal:
        return high_signal[:cap], False

    return ranked[: min(3, cap_by_other)], True


def _extract_json_object(content: str) -> Dict[str, Any]:
    """Extract first valid JSON object from LLM output, handling common GLM quirks.

    Handles:
    - Leading/trailing whitespace or markdown
    - Trailing explanation text after closing brace ("Extra data" error)
    - Multiple JSON objects (only first is used)
    """
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass

    # Find first '{' and walk the string to find its matching '}'
    start = content.find("{")
    if start < 0:
        raise json.JSONDecodeError("No JSON object found", content, 0)

    depth = 0
    in_str = False
    escaped = False
    for i, ch in enumerate(content[start:], start):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(content[start : i + 1])

    raise json.JSONDecodeError("Unterminated JSON object", content, len(content))


def _build_web_context_block(article: Dict[str, Any]) -> str:
    enrichment = article.get("enrichment") if isinstance(article.get("enrichment"), dict) else {}
    web_context = enrichment.get("web_context") if isinstance(enrichment, dict) else None
    if not isinstance(web_context, list) or not web_context:
        return ""

    lines = ["", "Web Context (supporting references, use as background only):"]
    for item in web_context:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip() or "(untitled)"
        snippet = str(item.get("snippet") or "").strip()
        if snippet:
            lines.append(f"- [{title}] {snippet}")
        else:
            lines.append(f"- [{title}]")

    return "\n".join(lines) if len(lines) > 2 else ""


def _as_str_list(value: Any, max_items: int) -> List[str]:
    """Coerce an LLM-returned field to a list of strings.

    Models sometimes return array fields as a single string (bulleted or
    plain). Iterating that string yields characters, so normalize: list ->
    keep strings; string -> split lines/bullets; anything else -> [].
    """
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
    elif isinstance(value, str):
        parts = [p.strip(" \t•*-·") for p in value.splitlines()]
        items = [p for p in parts if p]
        if len(items) <= 1:
            items = [value.strip()] if value.strip() else []
    else:
        items = []
    return items[:max_items]


def analyze_one(article: Dict[str, Any], model_alias: str, mock: bool = False) -> Dict[str, Any]:
    score = int(article.get("score", 0))
    summary = (article.get("summary") or "").strip()
    # Full text first (two-stage design: deep set is rescored on fetched
    # fulltext); teaser only as fallback for sources we could not fetch.
    text = (article.get("text") or "")[:6000]
    body = text if len(text) > len(summary) else summary

    prompt = (
        f"Allowed categories: {', '.join(CATEGORIES)}\n"
        f"Article title: {article.get('title','')}\n"
        f"Source: {article.get('source','')}\n"
        f"Published: {article.get('published','')}\n"
        f"URL: {article.get('url','')}\n"
        f"Phase-A score: {score}\n"
        f"Content:\n{body}\n"
        "If score < 4, do not include deep_analysis."
    )
    prompt += _build_web_context_block(article)
    if mock:
        data = {
            "category": "other",
            "english_summary": f"{article.get('title','')} — mock English summary.",
            "chinese_summary": f"{article.get('title','')}——模拟中文摘要。",
        }
        if score >= 4:
            data["deep_analysis"] = {
                "paragraph_summaries": ["Mock point 1", "Mock point 2"],
                "underwater_insights": "Mock contrarian insight.",
                "golden_quotes": ["Mock quote"],
            }
    else:
        last_exc: Exception = RuntimeError("no attempts made")
        for attempt in range(3):
            try:
                content = chat_completion(model_alias, SYSTEM, prompt)
                data = _extract_json_object(content)
                break
            except (json.JSONDecodeError, Exception) as exc:
                last_exc = exc
                if attempt < 2:
                    print(f"[phase_b] retry {attempt + 1}/2 for '{article.get('title', '')[:50]}': {exc}", file=sys.stderr)
        else:
            raise last_exc

    category = str(data.get("category", "other")).strip().lower()
    if category not in CATEGORIES:
        category = "other"
    article["category"] = category
    article["english_summary"] = str(data.get("english_summary", "")).strip()
    article["chinese_summary"] = str(data.get("chinese_summary", "")).strip()
    da = data.get("deep_analysis")
    if score >= 4 and isinstance(da, str) and da.strip():
        try:
            parsed = json.loads(da)
            da = parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            da = {}
    if score >= 4 and isinstance(da, dict):
        da["paragraph_summaries"] = _as_str_list(da.get("paragraph_summaries"), 5)
        da["golden_quotes"] = _as_str_list(da.get("golden_quotes"), 2)
        da["richard_takeaways"] = _as_str_list(da.get("richard_takeaways"), 3)
        if isinstance(da.get("underwater_insights"), list):
            da["underwater_insights"] = " ".join(str(v).strip() for v in da["underwater_insights"] if str(v).strip())
        article["deep_analysis"] = da
    return article


def write_single_article_md(item: Dict[str, Any], data_root: Path) -> None:
    if int(item.get("score", 0)) < 4:
        return
    category = item.get("category", "other")
    folder = data_root / category
    folder.mkdir(parents=True, exist_ok=True)
    date_s = parse_dt(item.get("published", "")).strftime("%Y-%m-%d")
    filename = f"{slugify(item.get('title','untitled'))}_{date_s}.md"
    p = folder / filename

    deep = item.get("deep_analysis") or {}
    bullets = deep.get("paragraph_summaries") or []
    quotes = deep.get("golden_quotes") or []
    stars = "⭐" * int(item.get("score", 0)) + "☆" * (5 - int(item.get("score", 0)))

    lines = [
        "---",
        f"title: \"{item.get('title','')}\"",
        f"date: \"{item.get('published','')}\"",
        f"source: \"{item.get('source','')}\"",
        f"url: \"{item.get('url','')}\"",
        f"category: \"{item.get('category','other')}\"",
        f"score: {int(item.get('score',0))}",
        "---",
        "",
        f"# {item.get('title','')}",
        "",
        f"## 📊 Evaluation Score: {int(item.get('score',0))}/5 ({stars})",
        "",
        "## 🇬🇧 English Summary",
        item.get("english_summary", ""),
        "",
        "## 🇨🇳 中文摘要 (Chinese Summary)",
        item.get("chinese_summary", ""),
    ]

    if int(item.get("score", 0)) >= 4:
        lines += [
            "",
            "## 🔍 Deep Analysis (Only if Score ≥ 4)",
            "### Key Points / Paragraph Summaries",
        ]
        for b in bullets[:5]:
            lines.append(f"- {b}")
        lines += [
            "",
            "### 💡 Underwater Insights (Hidden/Contrarian views)",
            str(deep.get("underwater_insights", "")),
            "",
            "### 💬 Golden Quotes",
        ]
        for q in quotes[:2]:
            lines.append(f"> \"{q}\"")

    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase B analysis (GLM) + deep-set")
    ap.add_argument("--input", required=True, help="scored-articles.json or preselected deep-set.json")
    ap.add_argument("--output", required=True, help="deep-set.json")
    ap.add_argument("--data-root", required=True, help="rss data root")
    ap.add_argument("--model", default="GLM", help="Model alias, default GLM")
    ap.add_argument("--mock", action="store_true", help="Mock mode without model API")
    ap.add_argument("--preselected", action="store_true", help="Treat --input as preselected deep-set list (V2)")
    args = ap.parse_args()

    scored_payload = load_json(Path(args.input), {})
    scored = scored_payload.get("articles", []) or []
    if args.preselected:
        deep_set = scored
        fallback_used = False
    else:
        deep_set, fallback_used = pick_deep_set(scored)

    print(f"[phase_b] model={args.model} deep_set={len(deep_set)} fallback_top3={fallback_used}")
    out_items: List[Dict[str, Any]] = []
    for i, article in enumerate(deep_set, start=1):
        try:
            analyzed = analyze_one(dict(article), args.model, mock=args.mock)
            out_items.append(analyzed)
            write_single_article_md(analyzed, Path(args.data_root))
            print(f"[phase_b] analyzed {i}/{len(deep_set)}")
        except Exception as e:
            print(f"[phase_b] SKIP index={i-1} (all retries failed): {e}", file=sys.stderr)
            # Degrade gracefully: include article with basic info, no deep analysis
            fallback = dict(article)
            fallback.setdefault("category", "other")
            fallback.setdefault("english_summary", "(Analysis unavailable)")
            fallback.setdefault("chinese_summary", "(分析不可用)")
            out_items.append(fallback)
            continue

    out_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": args.model,
        "fallback_top3": fallback_used,
        "article_count": len(out_items),
        "articles": out_items,
    }
    write_json(Path(args.output), out_payload)
    print(f"[phase_b] wrote {args.output}")


if __name__ == "__main__":
    main()
