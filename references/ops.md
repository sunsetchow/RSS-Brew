# RSS-Brew Operations Reference

This file captures practical operational checks for the current in-place app-ified RSS-Brew state.

## Environment
Project root:
```bash
~/rss-brew
```

Recommended shell setup:
```bash
cd ~/rss-brew
export PYTHONPATH=app/src
```

Optional conservative runtime settings:
```bash
export RSS_BREW_PHASE_A_LIMIT=5
export RSS_BREW_ENV=dev
```

## Primary runtime paths

### App entrypoint
```bash
app/src/rss_brew/cli.py
```

### Legacy runtime source of truth
```bash
scripts/
```

### Data root
```bash
~/rss-brew-data
```

### Scoring V2 shadow path (internal)
Use the additive shadow script (keeps production V1 cron path unchanged):
```bash
~/rss-brew-scoring-v2-shadow.sh
```

Defaults:
- Shadow data root: `~/rss-brew-data-shadow-v2`
- Runs with: `--scoring-v2`
- No user-visible delivery by default

Optional (for separate cron/manual dry-run):
```bash
RSS_BREW_V2_SHADOW_DRY_RUN=1 ~/rss-brew-scoring-v2-shadow.sh
```

## After-run checks

### 1. Inspect latest
```bash
python3 -m rss_brew.cli inspect latest \
  --data-root '~/rss-brew-data'
```

### 2. Check CURRENT pointer
```bash
~/rss-brew-data/daily/YYYY-MM-DD/CURRENT
```

### 3. Check published output exists
```bash
~/rss-brew-data/daily/YYYY-MM-DD/<run_id>/
```

### 4. Check delivery status
Read manifest field:
- `delivery_status`

## Check source health

1. Read the current data root's `sources.yaml` and the latest run's manifest and `run-stats/run-stats-*.json`. Compare the configured source count with `by_source`; a committed run or a nonzero total does not establish that every feed worked. Inspect `feed_status`, `feed_http_status`, `feed_entries`, `latest_published`, `feed_error`, and per-source `recent`, `new`, `fallback_used`, and `extract_fail`. Older run records may not have the feed-health fields.
2. Check every configured URL with the production `feedparser` parser or run `scripts/core_pipeline.py` with the real sources file and isolated scratch paths for `--dedup`, `--metadata`, `--output`, and `--run-stats-dir`. Use `--hours 0` to avoid normal historical article processing; the core script still writes its outputs, so never point these arguments at the production indexes for a health check. This runs no scoring or delivery. Count the resulting per-source statuses against the configuration. From the skill root:

   ```bash
   RSS_BREW_CHECK_DIR="$(mktemp -d "${TMPDIR%/}/rss-brew-source-health.XXXXXX")"
   ./venv/bin/python scripts/core_pipeline.py \
     --sources '~/rss-brew-data/sources.yaml' \
     --dedup "$RSS_BREW_CHECK_DIR/dedup.json" --metadata "$RSS_BREW_CHECK_DIR/metadata.json" \
     --output "$RSS_BREW_CHECK_DIR/articles.json" --run-stats-dir "$RSS_BREW_CHECK_DIR/stats" --hours 0
   ```

3. Treat HTTP errors, transport/parser failures, and a successfully returned feed with zero entries as distinct issues. Do not flag a feed merely because `recent` or `new` is zero: infrequent publishing and the lookback window are normal. Follow redirects and inspect parsed entries before treating a 301 as a failure; feedparser can report the original 301 while successfully returning entries.
4. Verify the feed title and sample article titles when an endpoint is empty or suspicious. WordPress page `/feed/` URLs can be comment feeds rather than post feeds; a main-site feed may be the correct alternative, but verify its content before changing `sources.yaml`. Distinguish feed connectivity from article full-text extraction: `fallback_used` means feed summary substituted for missing full text, while `extract_fail` counts items with neither usable full text nor summary.
5. Source health is written into `by_source` and warnings are emitted as `[source_health] WARNING`; the daily wrapper forwards those warnings in its status output on both success and failure. Verify simulated empty, HTTP-error, parse-error, and transport-exception cases and a healthy but old feed; verify wrapper syntax and actual scheduled notification delivery separately. A local test of warning output alone does not prove the notification was delivered.

## Operational facts in current phase
- CLI now prefers the skill venv interpreter
- dry-run through new CLI has been validated
- small real run through new CLI has been validated
- legacy scripts still remain the authoritative runtime layer

## Common failure classes

### 1. Wrong interpreter / missing dependency
Example symptom:
- `ModuleNotFoundError: No module named 'pydantic'`

Meaning:
- delegated scripts ran under system Python instead of the skill venv

### 2. Wrong path resolution
Meaning:
- `SKILL_ROOT`, `LEGACY_SCRIPTS_ROOT`, or local script path assumptions are wrong

### 3. Legacy script health issue
Meaning:
- syntax/path issue in `scripts/run_pipeline_v2.py` or sibling scripts

### 4. LLM scoring silently dead → integer rule-only scores (2026-11-21 incident)
Symptom: digest scores are all integers (rule-only), `phase_jev_score scored 0/N`,
every article `403 Cannot authenticate` from `api.typesafe.ai`; `deepset_rescore` also fails.
Meaning: `TYPESAFE_API_KEY` in the skill's `.env` was revoked/rotated server-side —
the file itself is unchanged, so nothing local hints at it. Richard rotated his key
around 2026-11-18 and updated `~/.hermes/.env` but not the rss-brew copy.
Response: sync the working key (fingerprint-compare the two `.env` files, never print
values), verify with `phase_jev_score.py --limit 2` (expect float model_scores like 3.7),
then check the log for `scored 0/` since the break can predate discovery by days.
Guards in place: digest rows carry `⚠️ rule-only` when `scored_by=failed`, digest
Pipeline Status shows `jev_scored: N/M`, and `~/.hermes/scripts/rss_brew_daily.sh`
prints a warning when the whole scoring phase died.

## Diagnose scoring, distribution, and missing analysis

1. Run `inspect latest` and read its manifest, staging path, and committed digest. Check `jev_scored`, per-article `scored_by`/`score_error`, and rescore status before attributing a discrepancy to provider failure.
2. Compare staging `ranked-articles.json`, `distribution.json`, `deep-set.json`, and `other-set.json` by URL. Inspect initial rank, `rule_score`, `model_score`, `final_score`, source, confidence, and guardrail counts; verify source eligibility and caps in the actual run configuration. Caps and eligibility can leave high-scoring items in other while filling deep set with lower-ranked eligible articles.
3. For a missing deep analysis, inspect the final deep-set `score`, `model_score`, `rescore`, and `deep_analysis` plus `phase_b_analyze.py`: the gate uses the rounded model score, not the displayed total. If the gate was met but analysis is missing, inspect generation errors separately.
4. For a suspected stale display, compare initial ranked and final deep-set fields and verify the current scorer and digest writer. Re-scoring may update `model_score` without recomputing `final_score`; report both values and their provenance. Do not infer a failed re-score from a stale displayed value.
5. Explain the result with the user's actual article names and values; distinguish initial ranking from full-text re-scoring and avoid describing a rounded derivative as an independent scoring system. Keep diagnosis read-only; a paid re-run or delivery requires separate authorization.

## Immediate response checklist
If a run fails unexpectedly:
- inspect latest manifest
- confirm CLI is using the venv-backed delegate path
- confirm `scripts/*.py` still compile
- confirm staging/published paths were created as expected
- compare against known good V1 run behavior documented in `app/docs/migration-v1.md`

## Failed-run triage (after downtime)

1. Read `run-records/<day>/<run_id>.json` — `failure_reason` names the phase that died (e.g. `render_digest_pdf_failed`); `status`, `delivery_status`, and `staging_path` come with it.
2. Everything before the failed phase is already on disk: fetch/filter/score/rank/distribute outputs sit intact under `.staging/<run_id>/` — read them directly instead of re-running paid scoring just to look at data.
3. Recovery is a fresh run, never a resume — finalize-resume is not implemented (`references/retry-architecture.md`). A fresh run cannot corrupt a previously published day: winner selection is committed-only and the zero-new guardrail protects same-day digests.
4. `metadata.json` / `processed-index.json` only advance on committed runs (top-level promotion happens at finalize), so a failed run leaves the dedupe index untouched — after a long gap a restart reprocesses the whole backlog; surface the backlog size and scoring-API cost to the user before a full run.
5. Whenever `failure_reason` mentions PDF render, apply the WeasyPrint `DYLD_FALLBACK_LIBRARY_PATH` fix from SKILL.md before rerunning.

## Current migration posture
This is still a transitional state.

Do:
- use the app CLI for new execution/testing
- keep legacy scripts intact
- document fixes during migration

Do not yet:
- remove legacy scripts
- rewrite orchestrator semantics during simple ops work
- redesign delivery as part of operational cleanup

## Known design debts (v2 candidates — discussed, not implemented)

- The PDF renderer parses the LLM's pseudo-Markdown digest with a hand-rolled regex parser (`scripts/render_digest_pdf_nextdraft.py`): one malformed field (Chinese colon, reflowed line) silently drops data. V2 direction: LLM emits structured JSON, templates render Markdown/HTML — the per-article YAML frontmatter already carries score/category/source/url.
- Reading-cost issues in current output: English and Chinese summaries are 1:1 translations of each other; Further Reading mixes in low-quality aggregator/social links (needs a domain allowlist); decorative emoji is an AI tell.
- Feed tiers: `sources.yaml` only carries `deepset_eligible`; the next step is explicit core/watchlist/experimental tiers so new feeds can be trialed without polluting the digest.
- Renderer alternative if WeasyPrint native-dep pain persists: for a once-a-day static PDF, Chromium print-to-pdf (Playwright) or Typst avoids the dlopen pitfall class entirely.
