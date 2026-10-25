"""TypeSafe Jev scoring questions for RSS-Brew.

Single source of truth for question wording. Each question asks one judgment
a person could make at a glance; levels are described as concrete situations;
the combination (summing, weighting, thresholds) stays in code (phase_jev_score.py).
"""
from __future__ import annotations

from typesafe_sdk import Noul, Score

# Reader context sent once in state; relevance anchors to it by path.
READER_PROFILE = (
    "The reader runs a daily tech/VC intelligence digest. Interest areas: "
    "AI frontier tech, VC/tech investment, China tech market, startup strategy, "
    "product design, productivity tools, learning & career."
)

# Cap article text so state + all questions fit comfortably in per-question 32k.
MAX_CONTENT_CHARS = 6000

DIMENSION_IDS = ("value_insight", "relevance", "depth_data", "authority", "objectivity")

# 5 levels per dimension; each level reads as a situation on its own.
# Position 0..4 is normalized to 0..1 (divide by 4) in code, then summed to model_score 0..5.
DIMENSION_QUESTIONS: dict[str, Score] = {
    "value_insight": Score(
        instructions=(
            "Does `content` give the reader non-obvious insight or material value "
            "beyond a restatement of the headline?"
        ),
        criteria=[
            "Headline echo: nothing beyond what `title` already states.",
            "A light recap of widely known facts with no new angle.",
            "One or two useful facts, or a mildly fresh angle, worth a skim.",
            "Substantive analysis or concrete data that changes how the reader sees the topic.",
            "Rare insight, original reporting, or primary data the reader could act on.",
        ],
    ),
    "relevance": Score(
        instructions=(
            "Given `reader_profile`, how relevant is `content` to the reader's "
            "interest areas today?"
        ),
        criteria=[
            "No connection to any of the reader's interest areas.",
            "Peripheral: touches an interest area only in passing.",
            "Clearly inside one interest area, but routine coverage of it.",
            "Directly serves a current monitoring or decision need in an interest area.",
            "Core signal for the reader's focus areas; missing it would leave a gap.",
        ],
    ),
    "depth_data": Score(
        instructions=(
            "How well does `content` support its claims with evidence?"
        ),
        criteria=[
            "No evidence: assertions only, no sources, numbers, or examples.",
            "Anecdotal: one unsupported claim or a single vague example.",
            "Some support: a few specifics but mostly assertion.",
            "Well supported: concrete data, named sources, or verifiable examples throughout.",
            "Rigorous: primary data, methodology, or deep technical detail.",
        ],
    ),
    "authority": Score(
        instructions=(
            "How authoritative is this piece, judging `source` and what `content` shows?"
        ),
        criteria=[
            "Unknown or low-credibility origin; claims cannot be checked.",
            "Aggregator or repost; no visible original reporting.",
            "Established outlet or named author covering the general beat.",
            "Expert author or outlet with a track record in this specific area.",
            "Primary actor or top-domain specialist writing from direct knowledge.",
        ],
    ),
    "objectivity": Score(
        instructions=(
            "How even-handed is `content` in its framing and treatment of competing views?"
        ),
        criteria=[
            "Overt spin: promotional, polemic, or fear-driven framing.",
            "Heavy slant: selective facts serving one narrative.",
            "Mixed: some balance but the framing leans clearly one way.",
            "Mostly balanced: competing views acknowledged where relevant.",
            "Neutral and even-handed; claims attributed and caveated.",
        ],
    ),
}

# Speculative check for rehashed/aggregated coverage (feeds rule filtering in code).
AGGREGATOR_QUESTION_ID = "aggregator_rehash"
AGGREGATOR_QUESTION = Noul(
    instructions=(
        "Is `content` mainly a rehash or aggregation of other coverage "
        "(roundup, syndicated repost, or repeated headlines) rather than "
        "original reporting or analysis?"
    ),
    criteria={
        "true": "The piece compiles, syndicates, or recaps other outlets' coverage with little original content.",
        "false": "The piece contains original reporting, analysis, or first-hand synthesis.",
    },
)


def build_state(article: dict, max_chars: int = MAX_CONTENT_CHARS) -> dict:
    """Named-field state; facts the code already knows are stated, not re-derived."""
    text = (article.get("text") or article.get("summary") or "").strip()
    return {
        "reader_profile": READER_PROFILE,
        "title": article.get("title", ""),
        "source": article.get("source", ""),
        "published": article.get("published", ""),
        "content": text[:max_chars],
    }


def jev_questions() -> dict:
    """Fresh question objects per request (SDK objects may be mutated per call)."""
    questions: dict = {qid: Score(instructions=q.instructions, criteria=list(q.criteria))
                       for qid, q in DIMENSION_QUESTIONS.items()}
    questions[AGGREGATOR_QUESTION_ID] = Noul(
        instructions=AGGREGATOR_QUESTION.instructions,
        criteria=dict(AGGREGATOR_QUESTION.criteria),
    )
    return questions
