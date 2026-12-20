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
- check each configured feed's connectivity and article availability; follow the source-health procedure in `references/ops.md`

## Assessing a proposed digest change

When Richard asks whether the digest *can* include a source or format, give him a read-only feasibility assessment. Sample real entries, trace what would reach the reader, then lead with the conclusion, likely cost and recommended choice. Treat the proposed sources, cadence and depth as options until he asks to implement them. For audio feeds, follow “Evaluate a podcast feed” in `references/ops.md`; for an OPML subscription list, run `./venv/bin/python scripts/probe_podcast_opml.py <file.opml>` first to build the per-feed current-state table (volume, duration, show-notes length, transcript/chapter coverage, GUID/link quirks). Podcasts are a separate project, not a `sources.yaml` addition: its PRD lives in the Podcast Digest project (see the `podcast-digest` skill; content v0.2); that project writes a Markdown issue plus an outbox JSON manifest, and RSS-Brew only reads that outbox in a later phase. Project paths, dedupe rule (feed_url + guid), transcript tiers and ASR model benchmarks live in the `podcast-digest` skill.

## Current recommended entrypoint

Use the app CLI from the skill root:

```bash
cd ~/rss-brew
export PYTHONPATH=app/src
set -a; source .env; set +a
./venv/bin/python -m rss_brew.cli --help
```

Common commands:

```bash
./venv/bin/python -m rss_brew.cli inspect latest --data-root "$RSS_BREW_DATA_ROOT"
./venv/bin/python -m rss_brew.cli dry-run --data-root "$RSS_BREW_DATA_ROOT" --debug
./venv/bin/python -m rss_brew.cli run --data-root "$RSS_BREW_DATA_ROOT" --debug
./venv/bin/python -m rss_brew.cli delivery update --data-root "$RSS_BREW_DATA_ROOT" --status sent
```

## Current architecture reality

RSS-Brew is in an in-place app-ification state:
- `app/` is the new app wrapper/container
- `app/src/rss_brew/cli.py` is the new entrypoint
- `scripts/` still contain the runtime source-of-truth semantics
- the app CLI intentionally delegates to legacy scripts in the current phase
- `app/src/rss_brew/compat/` holds FORKED copies of `core_pipeline.py`, `run_pipeline_v2.py` and `update_delivery_status.py`. Nothing syncs them: patch a legacy script and its compat twin in the same change, or the two drift silently (part of the known baseline test failures is exactly that drift). `grep -rn '<symbol>' scripts app/src` before assuming an edit is complete.

## Read these references as needed

- **Usage / commands:** `references/usage.md`
- **Operational checks / failure modes:** `references/ops.md`
- **Pipeline behavior / outputs:** `references/pipeline-spec.md`
- **Retry / finalize architecture:** `references/retry-architecture.md`
- **Migration / implementation status:** `docs/rss-brew-implementation-plan.md`

## Current default data root

```bash
$RSS_BREW_DATA_ROOT
```

Local paths and delivery addresses belong in the git-ignored `.env` at the skill root. Copy `.env.example` to `.env`, `chmod 600 .env`, and set `RSS_BREW_DATA_ROOT` and `RSS_BREW_EMAIL_TO` there. The code reads `RSS_BREW_DATA_ROOT` and falls back to `~/rss-brew-data` when it is unset. Source `.env` before manual runs (`set -a; source .env; set +a`). The local cron wrapper (`~/.hermes/scripts/rss_brew_daily.sh`) also sources `.env`, verifies `sources.yaml` exists under `RSS_BREW_DATA_ROOT`, and passes `--data-root` explicitly (it also honours `RSS_BREW_LOOKBACK_HOURS`). A `sources.yaml not found` failure means the configured data root is missing or stale. If the data root moves, update `.env` and the local wrapper, not code defaults; see `references/ops.md` → "Data root configuration and relocations".

## Important note

This skill is no longer just a loose script bundle. It is now a working app-wrapper around the legacy RSS-Brew runtime. Prefer the app CLI for new operations while keeping legacy scripts intact during migration.

## Runtime environment (verified)

- Single code copy since 2026-10-25: this skill dir (`~/rss-brew`) is the runtime source of truth and the git repo (remote: `git@github.com:sunsetchow/rss-brew.git`). The former duplicate at `~/.openclaw/workspace/skills/rss-brew` was deleted.
- Use the skill's `./venv/bin/python` for runtime checks and full runs; `requirements.txt` no longer includes WeasyPrint because PDF rendering is opt-in.
- Health-check the venv before a run: `./venv/bin/python --version`. A venv bound to a uv CPython can break with dyld `libpython` load errors after uv alias rebuilds (overnight updaters) — first restore the dylib via uv's stable alias-path symlink (see the Abort-trap-6 pitfall under Jev scoring; the cron wrapper self-heals this) and only recreate the venv if that fails. When spawning `./venv/bin/python` as a subprocess from another Python runtime (e.g. the execute_code kernel), strip inherited `PYTHONPATH`/`PYTHONHOME` from the child env — the parent's site-packages for a different minor version shadows C-extensions (`pydantic_core`) and fakes a broken venv; verify with a clean shell before rebuilding.
- RSS-Brew daily cron: `rss-brew-daily-digest` (daily 08:00 UK, no-agent wrapper, see SKILL.md). Runs are otherwise manual unless another cronjob is created. Before assuming a schedule exists or needs restoring, list cron jobs and match on rss-brew by name — do not trust cron IDs recalled from memory, they may belong to other projects.
- Before committing to this repo, check `git log --oneline -3` for commits you did not make AND `git status --short` for modifications you did not make: parallel Hermes sessions work this same repo and leave both landed commits and uncommitted edits mid-task. Re-read a file that differs from your in-memory copy instead of overwriting it, and stage by explicit path — never `git add -A` or `git commit -a` — so another session's in-progress edits cannot ride along in your commit. Name any files you deliberately left uncommitted, and why, in your summary.
- The full pytest suite is NOT green on a clean tree — never attribute baseline failures to your change. Capture the baseline WITHOUT disturbing the working tree by exporting HEAD and testing the copy:

  ```bash
  B=$(mktemp -d "${TMPDIR%/}/rss-brew-head.XXXXXX"); git archive HEAD | tar -x -C "$B"
  (cd "$B" && PYTHONPATH=app/src ~/rss-brew/venv/bin/python -m pytest app/tests/ -q -p no:cacheprovider)
  ```

  Run the same pytest invocation in the working tree and `diff` the sorted `FAILED` lines; an identical failure set is the pass condition. Prefer this to `git stash` — the tree can hold another session's uncommitted edits, so stashing mid-task is destructive. Current baseline: 10 failed / 34 passed — test_guardrail_todo x2 (fake_run_cmd lacks the render step), test_phase_model_score x3 (legacy `score` field mapping), test_phase_rank_distribute x2 (expect the retired 0.4 low-conf default), test_winner_selection_skeleton x3 (target the compat fork, which has no `rank_key`). Validate changes with targeted test files plus this baseline diff instead of expecting 0 failures.
- skill_manage rejects this skill's plugin-qualified name (`openclaw-imports:rss-brew`); address it by bare `rss-brew`, or edit `SKILL.md`/`references/` directly with the patch tool.

## Jev scoring (TypeSafe, experimental)

- `scripts/scoring_questions.py` — single source of truth for question wording: 5 dimension Scores (`value_insight`, `relevance`, `depth_data`, `authority`, `objectivity`; levels 0-4 written as concrete situations, normalized /4 then summed in code) + 1 speculative aggregator Noul. State uses named fields (reader_profile/title/source/published/content, content capped 6000 chars).
- `scripts/phase_jev_score.py` — sums the five normalized dimensions into `model_score` (0–5), derives `score = int(round(model_score))`, and uses the minimum dimension confidence. It records `jev_aggregator_probability`; check actual consumers before claiming it gates selection. Failed API calls surface as `score_error` rows.
- Requires `TYPESAFE_API_KEY` in `.env` (typesafe-sdk installed in venv). Usage: `set -a; source .env; set +a; ./venv/bin/python scripts/phase_jev_score.py --input new-articles.json --output scored-articles.json --workers 5`.
- Compare engines only on identical, full-text state. On thin input (feed summary only, ~100 chars) Jev returns low scores + near-zero `depth_data` + low confidence instead of inventing a high score — desirable for a digest (unfetched full text should demote an article) — while an LLM scorer inflates from source authority; a correlation number computed on thin input measures the input, not the engine.
- Verified on 10 fresh TechCrunch articles with full text: Jev 10/10 in 1.07s (5 workers) vs doubao-seed-2-1-lite 10/10 in 46s (~43x). Top-4 overlap between engines; doubao produced ties (5x 2.70), Jev a continuous distribution. `jev_aggregator_probability` cleanly flagged roundups/quick takes (0.75-0.84) vs original reporting (0.09-0.19).
- Strict two-stage semantics (user-confirmed, wired): `RSS_BREW_SCORER=jev` selects `phase_jev_score.py` for phase A in `run_pipeline_v2.py` (default stays doubao; `--mock` is doubao-only). `RSS_BREW_DEEPSET_RESCORE=1` runs `scripts/phase_deepset_rescore.py` between rank/distribute and phase_b: Tavily Extract → direct HTTP + trafilatura → teaser fallback, adding provenance fields (`fulltext_source`, `fulltext_chars`, `teaser_model_score` — rank output carries the teaser baseline in `final_score`). doubao/ARK remains only for deep-set text generation.
- Verified on the 2026-09-03 staging deep set: 5/5 fetched via Tavily, full-text scores 2.56–3.75 with healthy dimension spread (teaser `depth_data` ≈0 recovered to 0.49–0.74).
- Fetch lookback: the runner passes `--hours` to `core_pipeline.py` from `RSS_BREW_LOOKBACK_HOURS` (**24h default**, was core_pipeline's 48h). Per-entry published filter + processed-index dedup are unchanged; a committed same-day winner is preserved when a later run finds zero new articles.
- Deep-set selection has no score threshold: it uses initial rank, source eligibility and caps, and the top-3 confidence block; the topic cap is optional and defaults off. Phase B gates `deep_analysis` on rounded Jev `score >= 4`, not the displayed rule-plus-model total. Explain these as related values from one model, not separate scoring systems. Follow `references/ops.md` to investigate inversions, missing analysis, and stale displayed scores.
- Guardrail recalibrated for Jev's calibrated min-confidence (user-confirmed): keep the top-3 low-confidence block, `--low-confidence-threshold` default 0.4 → 0.2; phase_b analysis text cap raised 1800 → 6000 so full text feeds analysis.
- Status after the first full pipeline run: both env flags (`RSS_BREW_SCORER=jev` + `RSS_BREW_DEEPSET_RESCORE=1`) worked end-to-end and the run committed normally. phase_b runs on the `ARK_ANALYZE` alias (direct ARK gateway via `shared_utils.ark_completion`, smoke-tested); the Vertex path was disabled (403) and is no longer the default.
- Standing cron (created 2026-10-25 evening): `rss-brew-daily-digest` — daily 08:00 UK, no-agent wrapper `~/.hermes/scripts/rss_brew_daily.sh` (sources skill `.env`; 24h lookback, Jev, deepset rescore, same-day event clustering enabled 2026-12-02 with heat bonus off (dedup-only, folded articles render as 延伸阅读 links), ARK_ANALYZE, Quartz-style HTML email to the configured recipient). Status ping delivered to the Discord origin chat; non-zero exit sends an error alert. First run 2026-10-26 08:00.
- Event clustering: `RSS_BREW_EVENT_CLUSTER=1` runs `scripts/phase_event_cluster.py` between Phase A and rank/distribute — same-day `SAME_OCCURRENCE` dedup across English+Chinese feeds via one ARK call over compact integer IDs; representative prefers deepset-eligible within a <2.0 score gap; folded siblings attach as `related_coverage` and render as 延伸阅读 title links in digest + PDF. Spec: `references/pipeline-spec.md` Step 2.5 + `docs/prd-event-clustering-v1.md`; tests: `app/tests/test_phase_event_cluster.py`. Validate changes on real scored articles in isolated scratch paths (never production indexes) before flipping wrapper flags.
- Other-set per-source cap (Richard, 2026-12-02): Deep set keeps its `--source-cap` (3); the Other set runs with the cap DISABLED by default — `run_pipeline_v2.py` passes `--other-source-cap $RSS_BREW_OTHER_SOURCE_CAP` (default `0` = unlimited per source) so one dominant feed no longer squeezes multi-source cluster reps out, and they compete on `final_score` alone. Direct CLI calls without the flag still fall back to `--source-cap` (backward compat). `distribution.json` records `other_source_cap` (0 = unlimited). The cap is independent per set: deep usage does not consume other-set quota. Rank+distribute replay input is the CLUSTERED file (`clustered-articles.json`, n with `related_coverage`), not top-level `model-scored-articles.json` (pre-cluster).
- Deep-analysis spec (upgraded per Richard, 2026-10-25): phase_b SYSTEM prompt carries a reader profile (VC/TikTok BP&O/founder) and requires — for score>=4 — fact-anchored `paragraph_summaries` (3-5, concrete facts/names/numbers each), true `underwater_insights` (what the article does NOT say; banned from "raises questions" filler), VERBATIM `golden_quotes` from the article text, and `richard_takeaways` (2-3, tied to his interest areas, actionable). Analysis body prefers fetched fulltext (`text` up to 6000 chars) over the feed teaser — `body = summary or text` previously starved the analysis of the rescored fulltext. Model array-fields returned as strings are coerced (`_as_str_list`); a deep_analysis object returned as a JSON string is reparsed. digest_writer renders deep_analysis for every deep-set item that has one (the old `final_score >= 6.0` gate is gone) and includes a "Takeaways for Richard" section.
- Verified 2026-10-25 on the Grok political-bias article: 5 fact-loaded bullets (500 races, 92%/97%, 30-race no-search control, 1,240 hidden tokens), committed contrarian insight (weight-embedded vs search-layer bias asymmetry; OpenAI content deals shape GPT's sourcing), 2 verbatim quotes, 3 takeaways (API-layer due diligence for founders; auditable alignment layer as a product opportunity; LLM-summary source bias for TikTok BP&O data work).
- Pitfall (hit 2026-11-18 cron, exit 134): uv PRUNED cpython-3.12 from managed pythons overnight (Nov 17 08:02 success -> Nov 18 08:00 failure; ONLY one day failed — earlier runs on Nov 16/17 were fine). Old uv (0.11.6) venvs COPY the python binary with a single LC_RPATH `@executable_path/../lib` (= `venv/lib/`), so dyld resolution dies when the managed python is pruned. Fix applied 2026-11-18: venv recreated on 3.13 (`uv venv --python 3.13`) — new uv SYMLINKS venv/bin/python to the managed interpreter, structurally fixing rpath resolution. Wrapper self-heal kept as fallback: preflight `./venv/bin/python -c ""`, then symlink `libpython3.13.dylib` from the newest `cpython-3.13.*` dir (runtime glob). weasyprint REMOVED from requirements (PDF render abandoned per Richard) — the libgobject DYLD pitfall is gone with it.
- Symptom map (2026-11-18): ALL scores integer (final = rule_score only, model_score=0.0), `scored_by: failed` on every article, `score_error` = TypeSafe 403, rescore field `failed: ... 403`, no deep_analysis anywhere → **TYPESAFE_API_KEY rejected** (key died between Nov 17 08:02 and Nov 18 08:00; verified by direct curl -> 403 with the .env key, sdk version 0.7.5 unchanged). ARK (DEEPSEEK_*) unaffected — summaries still generated. Fix = Richard regenerates the key in the TypeSafe console and updates `.env` locally (never via chat).
- Pitfalls: `shared_utils.load_json`/`write_json` take `pathlib.Path`, not `str` — wrap CLI args in `Path(...)` or they raise `AttributeError` on `.exists()`/`.parent`. The Tavily key lives in `~/.openclaw/.env`, not the skill `.env`; `tavily_client._load_api_key()` already falls back there — reuse it instead of adding a second loader.

## Scoring provider (ARK Agent Plan, verified 2026-10-25)

- Scoring config lives in `.env` at the skill root (chmod 600, git-ignored): `DEEPSEEK_BASE_URL`, `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL`. Source it before runs: `set -a; source .env; set +a`.
- The key is the ARK **Agent Plan** dedicated key (`Scene=RealAgentPlanPersonal`), exported via `arkcli profile apikey get --plain` into `.env`. It is NOT a normal-pool key.
- Critical pitfall: Agent Plan keys only authenticate against the plan gateway `https://ark.cn-beijing.volces.com/api/plan/v3` — the ordinary `/api/v3` returns 401 `AuthenticationError` even though the key itself is valid. To diagnose credential/gateway mismatches, compare `arkcli api arkruntime.create_chat_completion --debug` (prints working URL + sha256 of the credential header) against the local key.
- Model: `doubao-seed-2-1-lite-260915` (lite tier, JSON-compliant). Both scoring phases auto-disable doubao thinking (`extra_body={"thinking":{"type":"disabled"}}` when base_url contains `volces.com`) to avoid burning reasoning tokens on bulk scoring.
- Verified end-to-end 2026-10-25: `phase_model_score.py` scored 1 real article through the production path; ~350 tokens/article with thinking off; Agent Plan Medium monthly quota headroom ~99%.

## Delivery: email mode (decided 2026-10-25)

- PDF render is **opt-in** (`RSS_BREW_RENDER_PDF=1`); the WeasyPrint/DYLD fix below stays documented for when it is re-enabled. Email mode replaces the PDF artifact.
- `scripts/email_digest.py` sends the committed digest as **styled HTML** (markdown → HTML via the `markdown` lib, installed in the venv; email-safe template with embedded CSS) through the **gog Gmail CLI** (`gog gmail send --body-html`, non-interactive OAuth as `<sender-account>`). agently-cli was rejected for automation: its two-phase confirmation cannot run unattended. Never send the digest as a plain-text body — the raw markdown source reads badly in a mail client. Format iterations: render the user's real digest content in 2-3 candidate HTML templates and send all of them (subjects tagged) for side-by-side comparison in the mail client — abstract style descriptions get vague choices. Current template: Quartz briefing style (black top rule, letter-spaced kicker 'The Briefing', dense gray body, amber underline links) — Richard's pick from three live-sample candidates; start future redesigns from it, not from scratch.
- Digest format (Richard feedback, 2026-10-26): every article title renders as a `### [title](url)` heading with flattened metadata bullets (Score/Source/note) — never a bullet-point title with nested sub-bullets, and never a raw URL line. Applies to both Deep Set and Other New Articles in `digest_writer.py`.
- Runner wiring: set `RSS_BREW_EMAIL_TO` (comma-separated recipients) and optionally `RSS_BREW_EMAIL_FROM_ACCOUNT` before `run_pipeline_v2.py`. The email step runs after commit/promotion and is non-fatal on failure.
- Recipient (Richard decision, 2026-10-25): the address configured in `RSS_BREW_EMAIL_TO` (same Gmail account as the sender, lands in INBOX). An alternate address showed no bounce but was never received — likely gateway filtering; verify delivery in the inbox before using another recipient. Full digest scope: deep set + other set.
- Verified 2026-10-25: digest delivered to the configured recipient (Gmail sent-ID `<message-id>`, INBOX confirmed); run manifest delivery_status set to `sent`.

## Known pitfall: macOS WeasyPrint PDF rendering

On macOS, `dry-run` / `run` can pass fetch, score, and staging but die at the final PDF render with `OSError: cannot load library 'libgobject-2.0-0'`. Installing the Homebrew glib/pango stack is NOT sufficient — uv-built CPythons carry no rpath to the Homebrew prefix, so dlopen cannot find the libraries. Verify the fix first:

```bash
cd ~/rss-brew
DYLD_FALLBACK_LIBRARY_PATH="$(brew --prefix)/lib" ./venv/bin/python -c "import weasyprint; print(weasyprint.__version__)"
```

The pipeline runner now injects this env var for the render step itself; only manual/direct WeasyPrint invocations need the export. Render fix verified 2026-10-25: the failed 2026-09-03 staging digest rendered successfully to PDF with the rebuilt venv + this env var. After a render failure, the staged JSON/Markdown under `.staging/<run_id>/` is still readable — recover with a fresh run, not a resume (see `references/retry-architecture.md`).
