---
name: rss-brew
description: Run and operate the RSS-Brew digest pipeline, including app CLI usage, dry-runs, latest-run inspection, delivery status updates, and retry/finalize-aware operations.
---

# RSS-Brew Skill

Use this skill when you need to:
- run the RSS-Brew pipeline
- inspect the latest run
- do a dry-run
- update delivery status
- understand the current migration/app-wrapper state
- troubleshoot retry/finalize behavior

## Current recommended entrypoint

Use the app CLI from the skill root:

```bash
cd ~/rss-brew
export PYTHONPATH=app/src
./venv/bin/python -m rss_brew.cli --help
```

Common commands:

```bash
./venv/bin/python -m rss_brew.cli inspect latest --data-root '~/rss-brew-data'
./venv/bin/python -m rss_brew.cli dry-run --data-root '~/rss-brew-data' --debug
./venv/bin/python -m rss_brew.cli run --data-root '~/rss-brew-data' --debug
./venv/bin/python -m rss_brew.cli delivery update --data-root '~/rss-brew-data' --status sent
```

## Current architecture reality

RSS-Brew is in an in-place app-ification state:
- `app/` is the new app wrapper/container
- `app/src/rss_brew/cli.py` is the new entrypoint
- `scripts/` still contain the runtime source-of-truth semantics
- the app CLI intentionally delegates to legacy scripts in the current phase

## Read these references as needed

- **Usage / commands:** `references/usage.md`
- **Operational checks / failure modes:** `references/ops.md`
- **Pipeline behavior / outputs:** `references/pipeline-spec.md`
- **Retry / finalize architecture:** `references/retry-architecture.md`
- **Migration / implementation status:** `docs/rss-brew-implementation-plan.md`

## Current default data root

```bash
~/rss-brew-data
```

## Important note

This skill is no longer just a loose script bundle. It is now a working app-wrapper around the legacy RSS-Brew runtime. Prefer the app CLI for new operations while keeping legacy scripts intact during migration.

## Runtime environment (verified)

- Single code copy since 2026-10-25: this skill dir (`~/rss-brew`) is the runtime source of truth and the git repo (remote: `git@github.com:sunsetchow/rss-brew.git`). The former duplicate at `~/.openclaw/workspace/skills/rss-brew` was deleted.
- venv rebuilt 2026-10-25 with `uv venv --python 3.12` + `uv pip install -r requirements.txt` (weasyprint 68.1 now pinned in requirements.txt). CLI `--help`/`inspect` also load with system `python3` + `PYTHONPATH=app/src`, but use `./venv/bin/python` for full runs.
- Health-check the venv before a run: `./venv/bin/python --version`. A venv bound to a specific uv CPython breaks (dyld `libpython` load errors) when that interpreter is upgraded away — recreate the venv rather than debugging it.
- RSS-Brew has no standing cron schedule; runs are manual unless a cronjob is created. Before assuming a schedule exists or needs restoring, list cron jobs and match on rss-brew by name — do not trust cron IDs recalled from memory, they may belong to other projects.

## Jev scoring path (phase_jev_score.py, experimental 2026-10-25)

- TypeSafe Jev (System One judgment model) as an alternative scorer. Question wording lives in `scripts/scoring_questions.py` (single source of truth); decision logic (normalize 0-4 levels → /4 → sum to model_score 0-5, min-confidence, aggregator gate) stays in `scripts/phase_jev_score.py`. Output is field-compatible with `phase_model_score.py` for rank/distribute (`score`, `model_score`, `confidence`), plus `jev_dimensions`, `jev_aggregator_probability`, `scored_by`.
- Requires `TYPESAFE_API_KEY` in `.env` (typesafe-sdk installed in venv). Usage: `set -a; source .env; set +a; ./venv/bin/python scripts/phase_jev_score.py --input new-articles.json --output scored-articles.json --workers 5`.
- Verified 2026-10-25 on 10 fresh TechCrunch articles with full text: Jev 10/10 in 1.07s (5 workers) vs doubao-seed-2-1-lite 10/10 in 46s (~43x). Top-4 overlap between engines; doubao produced ties (5x 2.70), Jev a continuous distribution. `jev_aggregator_probability` cleanly flagged roundups/quick takes (AI graveyard 0.84, wearables listicle 0.84, Starlink quick take 0.75) vs original reporting (Cyberselfish interview 0.09, Block voice model 0.19).
- Known behavior: on thin input (feed summary only, ~100 chars) Jev returns low scores + near-zero depth_data + low confidence instead of inventing a high score — desirable for a digest (unfetched full text should demote an article). Not yet wired into core_pipeline main chain.

## Scoring provider (ARK Agent Plan, verified 2026-10-25)

- Scoring config lives in `.env` at the skill root (chmod 600, git-ignored): `DEEPSEEK_BASE_URL`, `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL`. Source it before runs: `set -a; source .env; set +a`.
- The key is the ARK **Agent Plan** dedicated key (`Scene=RealAgentPlanPersonal`), exported via `arkcli profile apikey get --plain` into `.env`. It is NOT a normal-pool key.
- Critical pitfall: Agent Plan keys only authenticate against the plan gateway `https://ark.cn-beijing.volces.com/api/plan/v3` — the ordinary `/api/v3` returns 401 `AuthenticationError` even though the key itself is valid. To diagnose credential/gateway mismatches, compare `arkcli api arkruntime.create_chat_completion --debug` (prints working URL + sha256 of the credential header) against the local key.
- Model: `doubao-seed-2-1-lite-260915` (lite tier, JSON-compliant). Both scoring phases auto-disable doubao thinking (`extra_body={"thinking":{"type":"disabled"}}` when base_url contains `volces.com`) to avoid burning reasoning tokens on bulk scoring.
- Verified end-to-end 2026-10-25: `phase_model_score.py` scored 1 real article through the production path; ~350 tokens/article with thinking off; Agent Plan Medium monthly quota headroom ~99%.

## TypeSafe Jev scoring (added 2026-10-25)

- `scripts/scoring_questions.py` — single source of truth for question wording: 5 dimension Scores (`value_insight`, `relevance`, `depth_data`, `authority`, `objectivity`; levels 0-4 written as concrete situations, normalized /4 then summed in code) + 1 speculative aggregator Noul. State uses named fields (reader_profile/title/source/published/content, content capped 6000 chars).
- `scripts/phase_jev_score.py` — Jev scorer, field-compatible with `phase_model_score.py` output (`score`/`model_score`/`confidence` + `jev_*` extras). Usage: `set -a; source .env; set +a; ./venv/bin/python scripts/phase_jev_score.py --input new-articles.json --output scored.json --workers 4`. Requires `TYPESAFE_API_KEY` in `.env`. Failed API calls surface as `score_error` rows, never defaulted to a score.
- Verified 2026-10-25 on 5 staging articles: 0 failures. Comparison vs doubao on the same articles: Spearman 0.30, MAE 1.5 — Jev judges strictly what is in the state (one-line RSS teasers → `depth_data` ≈ 0), while doubao inflated scores from source authority. Neither is "wrong"; they measure different things.
- **Decided (Richard, 2026-10-25): strict two-stage semantics.** Teaser stage only filters "worth opening" topics with Jev's strict scores kept as-is; the deep set (5/day) gets a full-text fetch + Jev re-score before generation. doubao/ARK remains only for deep-set text generation, not bulk scoring.
- Next steps (not yet built): (1) env switch in `run_pipeline_v2.py` to select the scorer (default stays doubao until two-stage lands), (2) deep-set full-text fetch + re-score step, (3) review `low_confidence_threshold` guardrail against Jev's calibrated confidence (Jev min-confidence runs 0.0-0.52 on teasers), (4) cron schedule decision (RSS-Brew currently has no standing cron).

## Known pitfall: macOS WeasyPrint PDF rendering

On macOS, `dry-run` / `run` can pass fetch, score, and staging but die at the final PDF render with `OSError: cannot load library 'libgobject-2.0-0'`. Installing the Homebrew glib/pango stack is NOT sufficient — uv-built CPythons carry no rpath to the Homebrew prefix, so dlopen cannot find the libraries. Verify the fix first:

```bash
cd ~/rss-brew
DYLD_FALLBACK_LIBRARY_PATH="$(brew --prefix)/lib" ./venv/bin/python -c "import weasyprint; print(weasyprint.__version__)"
```

Then export `DYLD_FALLBACK_LIBRARY_PATH="$(brew --prefix)/lib"` for the pipeline run. Render fix verified 2026-10-25: the failed 2026-09-03 staging digest rendered successfully to PDF with the rebuilt venv + this env var. After a render failure, the staged JSON/Markdown under `.staging/<run_id>/` is still readable — recover with a fresh run, not a resume (see `references/retry-architecture.md`).
