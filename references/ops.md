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

When spawning `./venv/bin/python` as a subprocess from another Python runtime or harness (such as `execute_code`), strip inherited `PYTHONPATH` and `PYTHONHOME` from the child environment — a parent interpreter's site-packages for a different Python minor version shadows C-extensions like `pydantic_core` and triggers false `ImportError`s even when the skill venv is healthy. Verify `./venv/bin/python -c "import pydantic"` in a clean shell before diagnosing or rebuilding the venv. The daily cron wrapper clears `PYTHONPATH` and `PYTHONHOME` after sourcing `.env`, before its first Python preflight. With a 3.13 RSS-Brew venv, inheriting the Hermes worker’s 3.14 `site-packages` on `PYTHONPATH` reproduced the `ArgsKwargs` import error in `core_pipeline.py`; the same wrapper run with the paths cleared reached `committed` in an isolated data root.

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

### Data root relocations (it lives inside the Obsidian vault)

The data root is a directory inside Richard's Obsidian vault, so moving or re-syncing the vault breaks every hardcoded default at once. Read a `sources.yaml not found` failure as a stale data root, not as missing config: confirm where the vault actually lives now (`~/.hermes/scripts/granola_to_inbox.py` carries the current vault prefix, and the Obsidian app's `obsidian.json` lists open vault paths) before editing anything.

- The data root is hardcoded in six places besides the cron wrapper: `app/src/rss_brew/paths.py`, `scripts/{run_pipeline_v2,core_pipeline,update_delivery_status}.py`, and the `app/src/rss_brew/compat/` copies of those last three. Update them in one pass and verify with `grep -rn '<old prefix>' . --exclude-dir=venv --exclude-dir=.git` coming back empty, then check that `paths.DEFAULT_DATA_ROOT` resolves and `sources.yaml` exists beneath it.
- `~/.hermes/scripts/rss_brew_daily.sh` owns the root for the cron: it sets `RSS_BREW_DATA_ROOT`, verifies `sources.yaml` is present, and passes `--data-root` explicitly. Change the scheduled run's root in the wrapper, not by editing script defaults. Manual entrypoints (`rss_brew.cli run`, direct `run_pipeline_v2.py`) have no such check and silently fall back to those defaults, which is why both must stay in step.
- Put any "is this data root real?" preflight in the WRAPPER, never in a phase script. `run_pipeline_v2.py` creates the data root, `.staging/<run_id>/` and the run record BEFORE `core_pipeline.py` reads `sources.yaml`, so a guard inside a phase script only ever sees a directory the orchestrator just populated and cannot distinguish a stale root from a fresh one. A consequence worth knowing during triage: a run pointed at the wrong root leaves a `sources.yaml`-less skeleton (`run-records/` + `.staging/`) there — treat that as debris to clean up, not as live data.
- Run records and `latest-run.json` store ABSOLUTE paths, so records written before a move still name the old prefix. Readers must re-root rather than fail: `resolve_winner_publish_dir` falls back to `data_root/daily/<day>/<run_id>`, and `update_delivery_status.py` falls back to `data_root/run-records/<day>/<run_id>.json`. Never bulk-rewrite historical records to fix their paths — they are the audit trail.
- A vault move is wider than this pipeline, and the vault's subtrees do not necessarily keep the same relative layout (for example `workspace/` and `knowledge/` can land in different places). Fixing RSS-Brew does not fix the other consumers: `grep -rn '<old prefix>' ~/.hermes/scripts ~/.hermes/skills ~/.hermes/cron/jobs.json`, then report each stale consumer with its own correct destination instead of applying one blanket rewrite.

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

### 5. Inspect event clustering and digest inclusion
- The run manifest (`run-records/<day>/<run_id>.json`) does not store clustering metrics; read `<published_path>/event-clusters.json` (`status`, `input_count`, `output_count`, `clusters_merged`, `articles_folded`, `clusters[].representative`, `clusters[].related_coverage`) and the digest footer `## Pipeline Status`.
- `ranked-articles.json`, `deep-set.json`, and `other-set.json` are JSON objects wrapping lists under the `"articles"` key (not bare arrays).
- When fewer `延伸阅读` lines appear in the digest than `clusters_merged`, cross-check each cluster representative's rank, `final_score`, and source in `ranked-articles.json` and `distribution.json` before assuming a rendering bug — with `heat_bonus_step=0.0` (and `other_source_cap=0`), a multi-article cluster whose representative ranks below the `other_target` cutoff (or hits Deep Set `source_cap` / `deepset_eligible`, or `other_source_cap` if non-zero) is filtered out during distribution even though clustering succeeded.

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

3. Treat HTTP errors, transport/parser failures, and a successfully returned feed with zero entries as distinct issues. Do not flag a feed merely because `recent` or `new` is zero: infrequent publishing and the lookback window are normal. Follow redirects and inspect parsed entries before treating a 301 as a failure; feedparser can report the original 301 while successfully returning entries. Always probe candidate or suspect feed URLs with `./venv/bin/python` and `feedparser.parse()`, not raw `urllib`/`curl` — feeds with strict content negotiation can return HTTP 406 to plain HTTP clients while succeeding (HTTP 200) in production `feedparser`.
   - When swapping an existing feed URL in `sources.yaml` (such as switching to an alternate locale mirror), keep `name` unchanged and check whether `entry.id` GUIDs match the previous feed: `core_pipeline.py` keys source-scoped dedup as `guid:<sha256(f"{source.name}::{entry_guid}")>`, so keeping `name` prevents duplicate re-ingestion. Validate the swap in a scratch directory using a copy of production `processed-index.json` and a single-source scratch `sources.yaml` with `core_pipeline.py --hours 24` to confirm HTTP 200, `guid_dedup` hits on already-seen items, and `extract_fail: 0` on newly published items without modifying production indexes.
4. Verify the feed title and sample article titles when an endpoint is empty or suspicious. WordPress page `/feed/` URLs can be comment feeds rather than post feeds; a main-site feed may be the correct alternative, but verify its content before changing `sources.yaml`. Distinguish feed connectivity from article full-text extraction: `fallback_used` means feed summary substituted for missing full text, while `extract_fail` counts items with neither usable full text nor summary.
5. Before onboarding a new feed in `sources.yaml`, probe it live with `./venv/bin/python` + `feedparser` and `trafilatura`: verify HTTP status, 24h entry volume, `entry.id` uniqueness across distinct links (so source-scoped GUID dedup cannot collapse separate posts), and extracted text length vs summary length. Mark high-volume aggregator or short-summary feeds `deepset_eligible: false` so they populate Other New Articles without crowding long-form essays out of the Deep Set.
6. When modifying `core_pipeline.py` dedup keys or `processed-index.json`, remember that `normalize_dedup_and_metadata()` re-hashes bare 64-hex keys from their URL values on every load — any non-URL key class (like `guid:<sha256>`) must use a distinct prefix explicitly preserved there, otherwise dedup works only within one run and vanishes on the next. Verify changes with a two-run persistence test (`./venv/bin/python -m pytest app/tests/test_core_pipeline_dedup_health.py`; synthetic test summaries must be >= 80 chars to pass `extract_feed_summary`) plus a read-only round-trip check against the production `processed-index.json`.
5. Source health is written into `by_source` and warnings are emitted as `[source_health] WARNING`; the daily wrapper forwards those warnings in its status output on both success and failure. Verify simulated empty, HTTP-error, parse-error, and transport-exception cases and a healthy but old feed; verify wrapper syntax and actual scheduled notification delivery separately. A local test of warning output alone does not prove the notification was delivered.

## Evaluate a podcast feed

Richard's own subscription list is his Snipd OPML export (an `.opml` attachment in chat): parse each `<outline type="rss">` for `text` and `xmlUrl`; a placeholder `xmlUrl` that is not a URL is skipped. Dedupe episodes by `feed_url + guid`, never by the episode link or audio URL — several feeds ship no per-episode link or point it at the show home page.

Probe the whole list at once with `./venv/bin/python scripts/probe_podcast_opml.py <file.opml>` (skill venv's `feedparser`, parallel, JSON). Per feed it reports latest publish date, episodes in the last 30 days, median `itunes_duration`, median cleaned show-notes length, `podcast:transcript` / `podcast:chapters` counts over the last 20 entries, GUID/link uniqueness, and a probe of the newest transcript URL (status, content-type, first bytes). Feedparser exposes these as `podcast_transcript` (list of dicts with `href`/`type`) and `podcast_chapters`. Check a window of entries, not just the latest — transcript availability is per-episode and often partial (one show had 6/20).

1. Obtain the publisher’s RSS URL from its subscription page or the Apple Podcasts listing’s `feedUrl`. Use the skill venv’s `feedparser` to inspect several recent episodes per show. Record the sample size, episode link, GUID, audio enclosure, duration, cleaned show notes and any `podcast:transcript` tags. Inspect the item XML for multiple languages or formats. An enclosure identifies audio; it says nothing about available text.
2. Fetch an advertised transcript and validate the body. For WebVTT, check the `WEBVTT` header, nonempty timed cues and how close the final cue is to the stated duration. A host may serve valid subtitles as `application/octet-stream`. Label the example digest entry with its evidence source: publisher transcript, show notes or local transcription. Use chapter times supplied by the notes when only notes are available.
3. Replay the actual article rules on the proposed text. If page extraction fails, a cleaned feed summary below 80 characters drops out at fetch. Sponsor and subscription language together can trigger the promotion filter even on long notes. Report observed rejections separately from possible ones. Compare a dedicated podcast section with Deep Set eligibility for substantive transcripts; check whether rescoring would replace the transcript with the landing page or Phase B would analyze only its opening.
4. Preview a real episode heading, source label and timestamp with `scripts.email_digest.render_html()` in memory. Include a podcast-only day in the integration assessment because `build_digest()` returns early on an empty scored-article list. For recurring delivery, check the existing source-scoped GUID and episode-page fallback before proposing index changes; audio enclosure URLs can rotate.
5. Budget generation from the actual text length and planned number of chunks plus any final synthesis. Count optional ranking separately. If audio transcription is needed, use the `whisper` skill’s throughput procedure and compare the estimate with the delivery window. For a long episode, consider background transcription with a show-notes fallback so the morning email can go out on time.

Feed quirks that change the design:
- **Transcript format varies by host.** Transistor serves `transcript.txt` (no timecodes — usable for a summary, useless for jump timestamps) or `transcript.vtt` (cue times) depending on the episode; Substack serves VTT under content-type `application/octet-stream` — sniff the `WEBVTT` header, not the content-type. Some shows publish transcripts only on the episode page (HBR IdeaCast embeds a `transcript-section` in the HTML) or point to a YouTube playlist (All Else Equal) — decide explicitly whether that is in scope.
- **Show notes carry the timestamps when transcripts don’t.** Interview shows often put a full chapter outline in the notes (硅谷101’s 【你将听到】 has ~20 timecodes); those are exact strings and can be matched programmatically. Never let the summarizer invent a timestamp — validate each against a VTT cue (±2 s) or the notes text, and omit the block when neither exists.
- **Strip sponsor / subscription boilerplate before summarizing.** Show notes run 700–6,800 chars and are padded with ads and follow-us links that a model will otherwise summarize as content.
- The standalone Podcast Digest project (PRD in the knowledge vault under `1 Projects/Project_Podcast Digest/`) uses this probe for its current-state table and merges into RSS-Brew only via a structured outbox list.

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

## Adding optional pipeline stages (hardening checklist)

- **Optional artifact promotion**: In `scripts/run_pipeline_v2.py`, promote optional stage outputs (such as `clustered-articles.json` / `event-clusters.json`) with `sync_optional_file` rather than `copy_if_exists` so toggling a stage off removes stale top-level files from `data_root`. Validate optional staged JSON before accepting or publishing, and guard optional report reads in `digest_writer.py` with `try/except` so an unreadable optional file cannot abort digest generation.
- **UTC-safe sorting**: Never sort articles directly on `shared_utils.parse_dt()` — it returns naive `datetime.min` for missing/invalid dates, which raises `TypeError` against UTC-aware timestamps whenever a tie breaks on publish time (for example after adding a score bonus). Sort with `shared_utils.parse_dt_utc_ts()`.
- **Single retry layer and hard deadlines**: `shared_utils.ark_completion()` uses the OpenAI SDK (which retries by default); pass `max_retries=0` when wrapping it in an outer retry loop so retries do not multiply into multi-minute hangs, enforce one shared wall-clock deadline across batches with atomic fail-open passthrough, and pass a subprocess `timeout` in `run_pipeline_v2.py`.
- **Untrusted RSS text and downstream renderers**: Escape `<`/`>` as `\u003c`/`\u003e` inside JSON prompt blocks so RSS content cannot break out of XML delimiters. For any new `digest_writer.py` metadata line, sanitize labels (collapse newlines, HTML-escape `<`/`>`/`&`, escape Markdown specials), percent-encode `(` `)` in URLs, catch `ValueError` in `urlparse`, and register the new field label in `render_digest_pdf_nextdraft.py`'s `parse_digest()` matcher so Other-set metadata bullets are not split into separate articles.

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
6. Catch-up for a missed day: re-run the production wrapper (so the catch-up exercises the same code path the cron will) with `RSS_BREW_LOOKBACK_HOURS` widened to cover the gap since the last COMMITTED run, which `inspect latest` gives you. The 24h default silently drops anything published in the hours before the failed run; per-entry published filtering plus processed-index dedup make the wider window safe against duplicates.
7. Verify a catch-up in this order: `inspect latest` reports `status: committed` under the NEW run id; the log carries `[phase_jev_score] scored N/N`, `[deepset_rescore] rescored n/n` and `[email_digest] sent ... -> <recipient>`; then `gog gmail get <messageId> --json` shows `labelIds` containing `SENT`. The wrapper's own `✅ ... emailed` line only proves exit 0 — it is not delivery evidence.
8. The wrapper does NOT update delivery state. After a verified send, run `rss_brew.cli delivery update --status sent`, or the manifest stays `delivery_status: pending`. A `pending` field on a committed, delivered run is this known gap, not a failed send — check the mailbox before reporting a delivery problem.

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
