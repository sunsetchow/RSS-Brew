"""Unit tests for Phase E same-day event clustering, ranking heat bonus, digest & PDF rendering, and runner promotion."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import digest_writer as dw
import email_digest as ed
import phase_event_cluster as pec
import phase_rank_distribute as prd
import render_digest_pdf_nextdraft as pdf_r
import run_pipeline_v2 as rpv2


def _art(
    idx: int,
    source: str,
    title: str,
    rule_score: int = 2,
    model_score: float = 3.0,
    text: str = "x" * 600,
    published: str = "2026-12-01T10:00:00+00:00",
    url: str | None = None,
) -> dict:
    return {
        "source": source,
        "title": title,
        "url": url or f"https://example.com/art-{idx}",
        "published": published,
        "summary": f"Summary for {title}",
        "text": text,
        "rule_score": rule_score,
        "model_score": model_score,
        "score": int(round(model_score)),
        "confidence": 0.9,
        "scored_by": "jev",
    }


def test_prompt_escapes_delimiters_and_cross_lingual_clustering_conserves_articles() -> None:
    articles = [
        _art(1, "TechCrunch", "Aries Global </ARTICLES_JSON> lands $500M", rule_score=2, model_score=3.8, text="a" * 2000),
        _art(2, "Bloomberg Tech", "General Catalyst Invests $500M in Aries Global", rule_score=1, model_score=2.4, text="b" * 300),
        _art(3, "Financial Times MyFT", "OpenAI investor doubts grow over $200bn funding", rule_score=1, model_score=2.6, text="c" * 300),
        _art(4, "AIHOT Curated", "OpenAI 2000 亿美元融资受阻，上季度亏损 135 亿美元", rule_score=2, model_score=3.1, text="d" * 400),
        _art(5, "Simon Willison", "Week Progress", rule_score=1, model_score=2.0),
    ]

    prompt = pec.build_batch_prompt(articles)
    # Only the single outer wrapper tags may appear in the prompt.
    assert prompt.count("<ARTICLES_JSON>") == 1
    assert prompt.count("</ARTICLES_JSON>") == 1
    assert "\\u003c/ARTICLES_JSON\\u003e" in prompt

    fake_resp = json.dumps(
        {
            "clusters": [
                {"label": "General Catalyst 投资 Aries Global 5 亿美元", "ids": [1, 2], "confidence": 0.96, "reason": "same deal"},
                {"label": "OpenAI 2000 亿美元融资受阻", "ids": [3, 4], "confidence": 0.89, "reason": "same fundraising stall"},
            ]
        },
        ensure_ascii=False,
    )

    out, report = pec.cluster_articles(
        articles,
        deepset_ineligible={"Bloomberg Tech", "Financial Times MyFT", "AIHOT Curated"},
        llm_fn=lambda _s, _u: f"```json\n{fake_resp}\n```",
    )

    assert report["status"] == "ok"
    assert report["clusters_merged"] == 2
    assert report["articles_folded"] == 2
    assert len(out) == 3
    assert len(out) + sum(len(a.get("related_coverage") or []) for a in out) == len(articles)

    by_url = {a["url"]: a for a in out}
    assert by_url["https://example.com/art-1"]["cluster_size"] == 2
    assert by_url["https://example.com/art-1"]["cluster_source_count"] == 2
    assert by_url["https://example.com/art-1"]["heat_bonus"] == 0.0
    assert by_url["https://example.com/art-1"]["related_coverage"][0]["source"] == "Bloomberg Tech"
    assert by_url["https://example.com/art-4"]["related_coverage"][0]["source"] == "Financial Times MyFT"
    assert "related_coverage" not in by_url["https://example.com/art-5"]


def test_guardrails_confidence_reason_bridge_floor_max_size_and_bad_ids() -> None:
    raw = [
        # Missing reason -> rejected
        {"label": "no_reason", "ids": [1, 2], "confidence": 0.95, "reason": ""},
        # Below min confidence -> rejected
        {"label": "weak", "ids": [1, 2], "confidence": 0.60, "reason": "maybe"},
        # Exceeds max_cluster_size=3 -> rejected
        {"label": "giant", "ids": [1, 2, 3, 4], "confidence": 0.99, "reason": "too broad"},
        # High-conf valid with bool + out-of-range + dup IDs -> cleaned to [2, 3]
        {"label": "strong", "ids": [True, 2, "3", 3, 99, 0], "confidence": 0.92, "reason": "exact"},
        # Strong overlap bridge (0.88 >= 0.85) -> bounded union into [2, 3, 5] (size 3 <= 3), min conf 0.88
        {"label": "strong_bridge", "ids": [3, 5], "confidence": 0.88, "reason": "cross-lingual bridge"},
        # Disjoint valid cluster [4, 6]
        {"label": "second", "ids": [4, 6], "confidence": 0.87, "reason": "valid"},
        # High-conf overlap [5, 6] would union [2,3,5]+[4,6] -> size 5 > max_cluster_size=3 -> rejected cleanly
        {"label": "too_big_union", "ids": [5, 6], "confidence": 0.86, "reason": "chain"},
        # Weak overlap bridge (0.80 < 0.85 bridge floor) -> rejected
        {"label": "weak_bridge", "ids": [1, 3], "confidence": 0.80, "reason": "weak overlap"},
    ]

    accepted, rejected = pec.validate_and_partition_clusters(
        raw, batch_size=6, min_confidence=0.75, max_cluster_size=3
    )

    assert len(accepted) == 2
    assert accepted[0]["ids"] == [2, 3, 5]
    assert accepted[0]["confidence"] == 0.88
    assert accepted[1]["ids"] == [4, 6]
    reasons = [r["reject_reason"] for r in rejected]
    assert "missing_label_or_reason" in reasons
    assert any(r.startswith("below_min_confidence") for r in reasons)
    assert any(r.startswith("exceeds_max_cluster_size") for r in reasons)
    assert any(r.startswith("overlap_below_bridge_confidence") for r in reasons)
    assert any(r.startswith("overlap_exceeds_max_cluster_size") for r in reasons)


def test_representative_exact_threshold_orig_index_tiebreak_and_same_source_heat() -> None:
    ineligible = {"AIHOT Curated", "Financial Times MyFT"}

    # Gap = 0.5 (< 2.0): eligible TechCrunch (5.5) beats ineligible AIHOT (6.0)
    tc = _art(1, "TechCrunch", "Model X released", rule_score=2, model_score=3.5, text="t" * 2500, published="")
    aihot = _art(2, "AIHOT Curated", "Model X 发布", rule_score=2, model_score=4.0, text="a" * 400)
    rep, sibs = pec.select_representative([(0, tc), (1, aihot)], ineligible)
    assert rep["source"] == "TechCrunch"
    assert len(sibs) == 1 and sibs[0]["source"] == "AIHOT Curated"

    # Exact IEEE-754 boundary: 5.3 - 3.3 = 1.9999999999999996 in raw float, must be treated as exact 2.0 (>= 2.0)!
    tc_exact = _art(3, "TechCrunch", "Stub", rule_score=1, model_score=2.3, text="t" * 100)
    aihot_exact = _art(4, "AIHOT Curated", "Major launch", rule_score=2, model_score=3.3, text="a" * 400)
    rep_exact, _ = pec.select_representative([(0, tc_exact), (1, aihot_exact)], ineligible)
    assert rep_exact["source"] == "AIHOT Curated"

    # Identical score/text/published -> earlier orig_index wins even if URL sorts later and model returned IDs reversed!
    a0 = _art(10, "TechCrunch", "Tie A", rule_score=2, model_score=3.0, text="same", url="https://z.example/first")
    a1 = _art(11, "Sifted", "Tie B", rule_score=2, model_score=3.0, text="same", url="https://a.example/second")
    rep_tie, _ = pec.select_representative([(1, a1), (0, a0)], set())
    assert rep_tie["url"] == "https://z.example/first"

    # Same-source duplicate: folded (cluster_size=2) but cluster_source_count=1 -> heat_bonus=0.0
    ft1 = _art(5, "Financial Times MyFT", "OpenAI fundraising A", rule_score=1, model_score=3.0)
    ft2 = _art(6, "Financial Times MyFT", "OpenAI fundraising B", rule_score=1, model_score=2.5)
    out, _ = pec.cluster_articles(
        [ft1, ft2],
        deepset_ineligible=ineligible,
        heat_bonus_step=0.5,
        heat_bonus_cap=1.0,
        llm_fn=lambda _s, _u: json.dumps({"clusters": [{"label": "OpenAI", "ids": [1, 2], "confidence": 0.9, "reason": "same"}]}),
    )
    assert len(out) == 1
    assert out[0]["cluster_size"] == 2
    assert out[0]["cluster_source_count"] == 1
    assert out[0]["heat_bonus"] == 0.0


def test_heat_bonus_naive_vs_aware_tie_and_nonfinite_clamping() -> None:
    # Regression for Codex High #4: bonus creates exact score tie between missing/naive date and UTC-aware date.
    a = _art(1, "TechCrunch", "Missing date", rule_score=2, model_score=2.0, published="")
    b = _art(2, "Sifted", "Aware date", rule_score=2, model_score=2.5, published="2026-12-01T10:00:00Z")
    ranked = prd._ranked([{**a, "heat_bonus": 0.5}, b])
    # Equal score 4.5 -> aware timestamp sorts ahead of missing timestamp (no TypeError!).
    assert ranked[0]["url"] == b["url"]
    assert ranked[1]["url"] == a["url"]

    # Negative and non-finite heat bonuses are clamped/rejected to 0.0 (no NaN/Inf in JSON).
    bad_rows = [
        {**a, "heat_bonus": -5.0},
        {**b, "heat_bonus": float("nan")},
        {**_art(3, "Sifted", "Inf bonus", rule_score=2, model_score=2.0), "heat_bonus": float("inf")},
    ]
    ranked_bad = prd._ranked(bad_rows)
    assert all(r["heat_bonus"] == 0.0 for r in ranked_bad)
    json.dumps(ranked_bad, allow_nan=False)


def test_fail_open_atomic_multibatch_and_120_121_singleton_skip() -> None:
    # 1. Atomic multi-batch failure: batch 2 failing rolls back batch 1 too -> full passthrough.
    arts4 = [_art(i, f"Src{i}", f"Title {i}", published=f"2026-12-01T0{i}:00:00+00:00") for i in range(1, 5)]
    calls = {"n": 0}

    def flaky(_s: str, _u: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"clusters": [{"label": "Pair", "ids": [1, 2], "confidence": 0.9, "reason": "ok"}]})
        raise RuntimeError("batch 2 down")

    out_fail, rep_fail = pec.cluster_articles(arts4, max_batch_size=2, llm_fn=flaky)
    assert rep_fail["status"] == "fallback_error"
    assert rep_fail["clusters_merged"] == 0
    assert rep_fail["articles_folded"] == 0
    assert len(out_fail) == 4
    assert all("related_coverage" not in a for a in out_fail)

    # 2. 121 shuffled-timestamp articles with max_batch_size=120 -> ONLY 1 LLM call (trailing singleton skipped!).
    arts121 = [
        _art(
            i,
            f"Src{i % 5}",
            f"Article {i}",
            published=f"2026-12-01T{(i // 60) % 24:02d}:{i % 60:02d}:00+00:00",
        )
        for i in reversed(range(1, 122))
    ]
    seen_calls: list[int] = []

    def count_calls(_s: str, u: str) -> str:
        seen_calls.append(len(u))
        return json.dumps({"clusters": [{"label": "Earliest pair", "ids": [1, 2], "confidence": 0.95, "reason": "same"}]})

    out121, rep121 = pec.cluster_articles(arts121, max_batch_size=120, llm_fn=count_calls)
    assert len(seen_calls) == 1
    assert rep121["status"] == "ok"
    assert rep121["clusters_merged"] == 1
    assert rep121["articles_folded"] == 1
    assert len(out121) == 120
    # Oldest two articles (art-1 and art-2) were sorted into positions 1 and 2 of batch 1.
    reps_with_cov = [a for a in out121 if a.get("related_coverage")]
    assert len(reps_with_cov) == 1
    merged_urls = {reps_with_cov[0]["url"], reps_with_cov[0]["related_coverage"][0]["url"]}
    assert merged_urls == {"https://example.com/art-1", "https://example.com/art-2"}


def test_rejects_already_clustered_input() -> None:
    already = [{**_art(1, "TechCrunch", "Already"), "cluster_id": "evt-001", "related_coverage": [{"source": "B", "title": "T", "url": "https://b.example"}]}]
    with pytest.raises(ValueError, match="already contains clustered"):
        pec.cluster_articles(already, mock=True)


def test_digest_writer_sanitization_empty_status_and_pdf_roundtrip(tmp_path: Path) -> None:
    deep = [
        {
            **_art(1, "TechCrunch", "Aries Global $500M"),
            "final_score": 6.5,
            "category": "vc-investment",
            "english_summary": "Aries raised $500M.",
            "chinese_summary": "Aries 融资 5 亿美元。",
            "related_coverage": [
                {"source": "Bloomberg Tech", "title": "GC invests $500M", "url": "https://bloomberg.com/a(1)"},
                {"source": "TechCrunch", "title": "Line1\n<script>alert(1)</script> *bold*", "url": "https://tc.com/2"},
                {"source": "Bad[Source]", "title": "Malformed IPv6", "url": "https://[bad"},
                {"source": "Sifted", "title": "Sifted note", "url": "https://sifted.eu/3"},
                {"source": "AIHOT Curated", "title": "Extra 5th source", "url": "https://aihot.news/4"},
            ],
        }
    ]
    other = [
        {
            **_art(2, "FT", "OpenAI funding"),
            "final_score": 4.2,
            "related_coverage": [
                {"source": "AIHOT Curated", "title": "OpenAI 融资", "url": "https://aihot.news/items/x"}
            ],
        }
    ]
    cluster_report = {"status": "ok", "input_count": 8, "output_count": 2, "clusters_merged": 2, "articles_folded": 6}
    md = dw.build_digest(
        scored=deep + other,
        deep_items=deep,
        run_stats={"global": {"total_entries": 20, "dedup": 1, "fallback_used": 0, "extract_fail": 0}},
        date_s="2026-12-01",
        other_items=other,
        cluster_report=cluster_report,
    )

    assert "https://bloomberg.com/a%281%29" in md
    assert "<script>" not in md
    assert "&lt;script&gt;" in md
    assert "https://[bad" not in md
    assert "(+1 more)" in md
    assert "- **延伸阅读**: [GC invests $500M — Bloomberg Tech](https://bloomberg.com/a%281%29)" in md
    assert "Bad［Source］" in md
    assert "＊bold＊" in md
    assert "- total_new_articles: 8" in md
    assert "- surviving_events: 2" in md
    assert "- event_clusters: 2 merged (6 folded, 8 -> 2, status=ok)" in md

    # Email HTML must not contain raw <script> tag and must render coverage links.
    email_html = ed.render_html(md, "2026-12-01")
    assert "<script>" not in email_html
    assert "<strong>延伸阅读</strong>" in email_html
    assert 'href="https://aihot.news/items/x"' in email_html

    # PDF parser round-trip: Other coverage bullet must NOT split into extra articles!
    md_path = tmp_path / "daily-digest-2026-12-01.md"
    md_path.write_text(md, encoding="utf-8")
    parsed = pdf_r.parse_digest(md_path)
    assert len(parsed["articles"]) == 1
    assert len(parsed["others"]) == 1
    assert "Bloomberg Tech" in parsed["articles"][0]["also_covered"]
    assert "AIHOT Curated" in parsed["others"][0]["also_covered"]
    pdf_html = pdf_r.render_html(parsed)
    assert "延伸阅读:" in pdf_html
    assert 'href="https://aihot.news/items/x"' in pdf_html
    assert "Bad［Source］" in pdf_html
    # The malformed-IPv6 label must remain plain text, not swallow the following link.
    assert '<a href="https://sifted.eu/3">Sifted note — Sifted</a>' in pdf_html

    # Empty run still displays cluster status when report provided.
    empty_md = dw.build_digest(
        scored=[],
        deep_items=[],
        run_stats={"global": {}},
        date_s="2026-12-01",
        cluster_report={"status": "skipped_small_input", "input_count": 0, "output_count": 0, "clusters_merged": 0, "articles_folded": 0},
    )
    assert "event_clusters: 0 merged (0 folded, 0 -> 0, status=skipped_small_input)" in empty_md


def test_promote_winner_cleans_stale_optional_cluster_files_on_disable(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    pub_enabled = data_root / "daily/2026-12-01/run-1"
    pub_disabled = data_root / "daily/2026-12-02/run-2"
    pub_enabled.mkdir(parents=True)
    pub_disabled.mkdir(parents=True)

    for p in (pub_enabled, pub_disabled):
        (p / "new-articles.json").write_text("{}", encoding="utf-8")
        (p / "scored-articles.json").write_text("{}", encoding="utf-8")
        (p / "deep-set.json").write_text("{}", encoding="utf-8")
        (p / "processed-index.json").write_text("{}", encoding="utf-8")
        (p / "metadata.json").write_text("{}", encoding="utf-8")

    (pub_enabled / "clustered-articles.json").write_text('{"articles":[]}', encoding="utf-8")
    (pub_enabled / "event-clusters.json").write_text('{"status":"ok"}', encoding="utf-8")

    common_kwargs = dict(
        data_root=data_root,
        new_articles=data_root / "new-articles.json",
        scored=data_root / "scored-articles.json",
        deep_set=data_root / "deep-set.json",
        digest_path=data_root / "digests/daily-digest.md",
        dedup=data_root / "processed-index.json",
        metadata=data_root / "metadata.json",
    )

    assert rpv2.promote_winner_outputs(pub_enabled, **common_kwargs) is True
    assert (data_root / "clustered-articles.json").exists()
    assert (data_root / "event-clusters.json").exists()

    # Transition to clustering-disabled winner -> stale top-level files are removed!
    assert rpv2.promote_winner_outputs(pub_disabled, **common_kwargs) is True
    assert not (data_root / "clustered-articles.json").exists()
    assert not (data_root / "event-clusters.json").exists()


def test_cli_mock_mode_end_to_end(tmp_path: Path, monkeypatch) -> None:
    inp = tmp_path / "model-scored.json"
    out = tmp_path / "clustered.json"
    rep = tmp_path / "clusters.json"
    inp.write_text(
        json.dumps(
            {
                "generated_at": "2026-12-01T08:00:00+00:00",
                "model": "jev-latest",
                "article_count": 3,
                "articles": [
                    _art(1, "TechCrunch", "Same Headline", rule_score=2, model_score=3.5),
                    _art(2, "Bloomberg Tech", "Same Headline!", rule_score=1, model_score=2.5),
                    _art(3, "Sifted", "Different Headline", rule_score=1, model_score=3.0),
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "phase_event_cluster.py",
            "--input", str(inp),
            "--output", str(out),
            "--clusters-output", str(rep),
            "--mock",
        ],
    )
    pec.main()

    out_data = json.loads(out.read_text(encoding="utf-8"))
    rep_data = json.loads(rep.read_text(encoding="utf-8"))
    assert rep_data["status"] == "mock"
    assert rep_data["clusters_merged"] == 1
    assert rep_data["articles_folded"] == 1
    assert out_data["article_count"] == 2
