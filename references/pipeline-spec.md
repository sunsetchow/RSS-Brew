# RSS-Brew Pipeline Specification

This file details the procedural logic of the RSS-Brew pipeline, orchestrated by `scripts/run_pipeline_v2.py` (the runtime source of truth; the app CLI delegates to these scripts).

## 1. Stage Order

```
core_pipeline (fetch) → rule_filter_score → phase A score
  → [phase_event_cluster, env-gated] → rank_distribute
  → [deepset rescore, env-gated] → phase_b analyze → digest_writer
  → [PDF render, env-gated] → commit/promote → email (env-gated)
```

## 2. Stage Details

### Step 1: Fetch & de-duplication (`core_pipeline.py`)
- Lookback window: **24h default**, set by the runner from `RSS_BREW_LOOKBACK_HOURS` (override for catch-up runs after a missed day). Filter is per-entry: `published < now - hours` counts as `old` and is dropped.
- De-dup: `processed-index.json` by source-scoped GUID hash (`guid:<sha256>`) first, then canonical-URL hash (`<sha256>`), plus in-run normalized-title dedup. `normalize_dedup_and_metadata()` preserves `guid:<sha256>` keys across runs, and URL-hash hits backfill missing GUID keys so already-processed articles survive later URL churn.
- Per-source health: `by_source` records `feed_status`, `feed_http_status`, `feed_entries`, `latest_published` (newest valid entry timestamp across the full feed, independent of lookback cutoff), and `feed_error`; non-ok feeds emit `[source_health] WARNING` lines forwarded by the daily wrapper.
- Full text: trafilatura fetch+extract at ingest; falls back to the feed summary (one-line teaser) when extraction fails. Thin text at this stage is the root cause of low teaser scores — not a scorer bug.

### Step 2: Rule filter + Phase A scoring
- `phase_rule_filter_score.py` (heuristics) then Phase A model scoring.
- Scorer selection: `RSS_BREW_SCORER=jev` → `phase_jev_score.py` (TypeSafe, typed questions); anything else → `phase_model_score.py` (doubao, prompt-and-parse). Both write the same scored-articles schema. `--mock` is doubao-only.

### Step 2.5: Same-day event clustering (`phase_event_cluster.py`, `RSS_BREW_EVENT_CLUSTER=1`, opt-in)
- Single-batch ARK LLM call (`ark_completion`, `temperature=0`, `max_retries=0`, thinking disabled, 90s wall-clock budget) over compact integer IDs (`1..N`) to collapse exact `SAME_OCCURRENCE` duplicates across English and Chinese feeds before distribution. Catch-up runs `> 120` articles chunk by UTC publish time (skipping trailing singletons; cross-boundary pairs are a documented V1 recall boundary).
- Representative selection prefers `deepset_eligible=True` within a `< 2.0` score gap (6-decimal comparison) so short-summary aggregators do not crowd out eligible full-text articles; folded siblings attach as `related_coverage` (rendered as `延伸阅读` title links `[title — source](url)`, up to 4 plus `(+N more)`, in the digest and optional PDF).
- Fail-open & atomic: any LLM/timeout/parse/subprocess failure (or invalid output) cleans partial artifacts and passes `model-scored-articles.json` through unmodified so daily delivery never blocks.
- Multi-source heat bonus is off by default (`RSS_BREW_EVENT_HEAT_BONUS=0`); when enabled, `heat_bonus = min(cap, (independent_sources - 1) * step)` adds into `final_score` in `phase_rank_distribute.py`.

### Step 3: Rank & distribute (`phase_rank_distribute.py`)
- **Deep set selection has NO score threshold.** It takes the top `deep_target` (5) by rank, subject to:
  1. Source blacklist: `sources.yaml` entries with `deepset_eligible: false` never enter the deep set (high-volume news/paywalled/curated-teaser feeds such as FT MyFT, Bloomberg Tech, Sifted, and AIHOT Curated are marked).
  2. `source_cap` (default 3 per source); topic cap (default 2) applies only when explicitly enabled and a normalized topic exists.
  3. Top-3 low-confidence block: while fewer than 3 deep slots are filled, skip items with confidence < `--low-confidence-threshold` (default **0.2**, recalibrated for Jev's calibrated min-confidence).
- The other set takes remaining ranked articles up to `other_target` (12), governed by an independent `--other-source-cap` (per-set counters are separate, so Deep Set usage does not consume Other Set quota). `run_pipeline_v2.py` passes `--other-source-cap $RSS_BREW_OTHER_SOURCE_CAP` with default `0` (unlimited per source) so multi-source cluster representatives compete purely on `final_score` rather than being squeezed out by a high-volume feed; direct CLI calls omitting `--other-source-cap` fall back to `--source-cap` for backward compatibility, and `distribution.json` records the effective `other_source_cap` (`0` = unlimited). Source eligibility and Deep Set caps can still place lower-ranked eligible articles in Deep Set while higher-ranked ineligible ones remain in Other Set.
- When replaying `phase_rank_distribute.py` offline for a run with event clustering enabled, pass the run's `clustered-articles.json` (not top-level `model-scored-articles.json`, which is pre-cluster and drops `related_coverage` while reintroducing folded duplicates).

### Step 4: Deep-set full-text re-score (`phase_deepset_rescore.py`, `RSS_BREW_DEEPSET_RESCORE=1`)
- Select deep-set members using initial scores, then re-score those members on fetched full text; initial scoring may already have full text. Re-scoring preserves the initial selection and order.
- Fetch order per article: Tavily Extract → direct HTTP + trafilatura → teaser fallback (marked `fulltext_source=fallback_teaser`).
- Inspect the current scorer and writer before reporting displayed scores: the current re-scorer updates `model_score` and `score` but retains the initial `final_score`, which the digest displays. Thus a successful re-score can leave the visible score stale; compare the initial ranked and final deep-set records by URL before diagnosing.

### Step 5: Analysis (`phase_b_analyze.py`)
- Model alias `ARK_ANALYZE` (direct ARK gateway via `shared_utils.ark_completion`). The Vertex path (`VERTEX_*` aliases) is disabled on the current Google Cloud project (API 403) and is no longer the runner default.
- `score >= 4` gates generation of `deep_analysis` (paragraph summaries, underwater insights, golden quotes); English/Chinese summaries generate regardless. In the Jev path, `score = int(round(model_score))` is derived from the same model score, after full-text re-scoring when successful; it excludes `rule_score`. The displayed `final_score` is a separate rule-plus-initial-model total, not another model's rating. Python uses ties-to-even rounding (3.5 → 4, 4.5 → 4).
- Analysis input text cap: 6000 chars. On repeated model failure the article degrades gracefully to "(Analysis unavailable)" instead of failing the run.

### Step 6: Digest + delivery
- `digest_writer.py` renders `daily-digest-YYYY-MM-DD.md` from deep + other sets.
- PDF render is opt-in (`RSS_BREW_RENDER_PDF=1`); email mode replaces the PDF artifact.
- `email_digest.py` (gated by `RSS_BREW_EMAIL_TO`): renders the digest markdown → styled HTML (markdown lib, email-safe template) and sends via gog Gmail. Runs after commit/promotion; failure is non-fatal (digest is already committed).

## 3. Environment Variable Contract (runner)

| Variable | Default | Effect |
|---|---|---|
| `RSS_BREW_SCORER` | `doubao` | Phase A scorer engine (`jev` or `doubao`) |
| `RSS_BREW_EVENT_CLUSTER` | off | `1` enables same-day event clustering before ranking |
| `RSS_BREW_EVENT_CLUSTER_MIN_CONF` | `0.75` | Minimum confidence to merge a cluster |
| `RSS_BREW_EVENT_HEAT_BONUS` | `0` | Optional score bonus per additional independent source |
| `RSS_BREW_EVENT_HEAT_CAP` | `1.0` | Cap on multi-source event heat bonus |
| `RSS_BREW_OTHER_SOURCE_CAP` | `0` | Per-source cap for Other Set only (`0` = unlimited; Deep Set keeps `--source-cap`) |
| `RSS_BREW_DEEPSET_RESCORE` | off | `1` enables the deep-set full-text re-score stage |
| `RSS_BREW_LOOKBACK_HOURS` | `24` | Fetch window in hours |
| `RSS_BREW_RENDER_PDF` | off | `1` enables WeasyPrint PDF render |
| `RSS_BREW_EMAIL_TO` | unset | Comma-separated digest recipients |
| `RSS_BREW_EMAIL_FROM_ACCOUNT` | unset | gog `--account` override |
| `RSS_BREW_PHASE_A_LIMIT` | unset | Dev-only cap on articles scored (requires `--debug`) |
| `RSS_BREW_ENV` | unset | `dev` enables the limit path |

## 4. Resilience & State Management

### 4.1 Per-Run Manifest (`run-records/<date>/<run_id>.json`)
Tracks `status` (running → staged → finalize_in_progress → committed/failed), `new_articles`, `deep_set_count`, `staging_path`, `published_path`, and `delivery_status` (separate from pipeline status; update via `update_delivery_status.py`).

### 4.2 Winner Selection
Winner is selected from **committed** manifests on the same day, ranked by `new_articles` desc, `deep_set_count` desc, `finalize_finished_at` asc.

### 4.3 Guardrail
If an existing committed winner has `new_articles > 0`, a same-day run with `new_articles = 0` skips scoring/analysis and preserves the winner (`guardrail_nonzero_committed_winner_preserved`).

### 4.4 Finalize & Publish (Transactional)
- Protected by `daily/<date>/.finalize.lock` (fcntl.flock).
- **Promotion:** only the winner's staged contents (including index/metadata snapshots) are copied to top-level outputs and versioned paths (`daily/<date>/<run_id>/`).
- **CURRENT pointer:** final step writes `daily/<date>/CURRENT` pointing to the winning `run_id`.

## 5. Model Routing

| Stage | Alias | Backend | Notes |
|---|---|---|---|
| Phase A (doubao path) | `CHEAP` | ARK gateway, OpenAI-compatible | doubao thinking auto-disabled for volces.com base URLs |
| Phase A (Jev path) | `jev-latest` | TypeSafe System One | typed Score/Noul questions, no JSON parsing |
| Deep-set re-score | `jev-latest` | TypeSafe | reuses `scoring_questions.py` wording |
| Phase B generation | `ARK_ANALYZE` | ARK gateway | same `DEEPSEEK_*` env contract as scoring |
| Phase B (legacy) | `GLM`, `VERTEX_*` | openclaw CLI / Vertex SDK | Vertex currently 403; GLM routes via openclaw CLI |

Credentials: scoring + generation share the skill-root `.env` (`DEEPSEEK_BASE_URL`/`DEEPSEEK_API_KEY`/`DEEPSEEK_MODEL`, ARK Agent Plan key); the Tavily key lives in `~/.openclaw/.env`; `TYPESAFE_API_KEY` in the skill `.env`.

## 6. Output Artifacts
- Digest markdown: `daily/<date>/<run_id>/digests/daily-digest-YYYY-MM-DD.md`
- PDF (only when `RSS_BREW_RENDER_PDF=1`): `rss-brew-digest-YYYY-MM-DD.pdf` via `render_digest_pdf_nextdraft.py`
- Email: HTML rendering of the digest markdown, sent by `email_digest.py` after promotion
