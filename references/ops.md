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
