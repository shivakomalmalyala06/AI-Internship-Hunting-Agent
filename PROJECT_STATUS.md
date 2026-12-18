# Project Status — AI Internship Hunting Agent

Last Updated: 2026-12-18
Current Phase: **Phase 10 Complete** (maintenance: Firecrawl v2 migration, Gemini structured-output schema fix)

---

## Phase Overview

| Phase | Name | Status |
| --- | --- | --- |
| Phase 0 | Requirements and repository setup | **Completed** |
| Phase 1 | Local foundation and test harness | **Completed** |
| Phase 2 | Firecrawl discovery and verification | **Completed** |
| Phase 3 | Resume parsing and profile evidence | **Completed** |
| Phase 4 | Eligibility and matching | **Completed** |
| Phase 5 | Resume generation | **Completed** |
| Phase 6 | Application guides and reports | **Completed** |
| Phase 7 | Resume Evolution | **Completed** |
| Phase 8 | Persistent storage and delivery | **Completed** |
| Phase 9 | GitHub Actions deployment | **Completed** |
| Phase 10 | End-to-end validation | **Completed** |

---

## Completed Tasks (Phase 0 & Phase 1)

- [x] Inspected environment and reviewed `AI_Internship_Hunting_Agent_PRD_Antigravity_v1.2.docx`.
- [x] Created modular repository directory structure under `AI-Internship-Hunting-Agent/`.
- [x] Created `PROJECT_REQUIREMENTS.md`, `docs/architecture.md`, `README.md`, and `PROJECT_STATUS.md`.
- [x] Created `requirements.txt`, `.env.example`, and secure `.gitignore`.
- [x] Implemented Pydantic configuration loading, `.env` parsing, preference validation, and live-mode secret checks (`app/config/`).
- [x] Implemented structured JSON/text logging with `run_id` context and secret redaction (`app/utils/logging.py`).
- [x] Implemented core PRD Section 11 data models (`app/database/models.py`) and JSON schemas (`data/schemas/`).
- [x] Created synthetic, PII-free sample job fixtures (`data/sample_jobs/sample_jobs.json`).
- [x] Implemented `MockFirecrawlClient` (`app/discovery/`) and `MockGeminiClient` (`app/intelligence/`) with quota tracking and error simulation.
- [x] Implemented Phase 1 pipeline runner (`app/agent/runner.py`) and CLI entry point (`app/main.py`).
- [x] Created and executed `pytest` test suite covering config, logging/redaction, models/schemas, mock clients, CLI runner, and `.gitignore` security checks (20/20 passed).

## Completed Tasks (Phase 2)

- [x] Extended `Job` model and `job.schema.json` with `ProvenanceRecord`, `canonical_url`, and `is_internship`.
- [x] Implemented budget-aware discovery query builder (`app/discovery/queries.py`).
- [x] Implemented URL canonicalisation, company/title/location normalisation, fingerprinting, and provenance-preserving deduplication (`app/discovery/normalizer.py`).
- [x] Implemented conservative employer source verification with per-run URL caching (`app/discovery/verifier.py`).
- [x] Implemented live `FirecrawlClient` (`app/discovery/firecrawl_client.py`) with quota/auth/block handling and offline unit tests.
- [x] Wired Phase 2 discovery/deduplication/verification pipeline into `app/agent/runner.py` and expanded synthetic fixtures.
- [x] Verified full Phase 2 `pytest` test suite (27/27 passed) and CLI mock execution.

## Completed Tasks (Phase 3)

- [x] Added `ConfirmationStatus`, `ProfileFactRecord`, `UserProfileCorrection`, and `ParsedResumeResult` models (`app/database/models.py`).
- [x] Implemented PDF/DOCX/text master resume parser with PII stripping, source passage provenance, and ambiguity flagging (`app/resume/parser.py`).
- [x] Implemented canonical profile bundle store and explicit user correction engine (`app/resume/profile_store.py`).
- [x] Implemented `SHIVA_PROFESSIONAL_IDENTITY.md` generator with writing principles and source/confirmation tags (`app/resume/identity.py`).
- [x] Wired `--build-identity` and `--resume-file` CLI flows into `app/main.py` and private profile loading into `app/agent/runner.py`.
- [x] Verified full Phase 3 `pytest` test suite (33/33 passed) and generated private canonical profile & identity artifacts.

## Completed Tasks (Phase 4)

- [x] Added configurable `ScoringWeights` (PRD Section 9) and hard-eligibility override fields on `JobMatch`.
- [x] Implemented deterministic Python eligibility & preference filters (`app/matching/filters.py`) executed before Gemini API calls.
- [x] Implemented explainable 100-point fit scoring engine & ranker (`app/matching/scorer.py`) preserving `Mind OS` in-progress labels and never inferring unknown requirements.
- [x] Implemented live `GeminiClient` (`app/intelligence/gemini_client.py`) using minimum non-PII profile context, structured JSON validation, and quota/auth error handling.
- [x] Wired deterministic filtering, Gemini analysis, and ranked scoring into `app/agent/runner.py`.
- [x] Verified full Phase 4 `pytest` test suite (40/40 passed) and CLI mock matching (`top_scores: [90, 87, 78]`).

## Completed Tasks (Phase 5)

- [x] Added `ClaimVerificationStatus`, `ResumeClaim`, `ResumePlan`, and `ResumeValidationResult` models (`app/database/models.py`).
- [x] Implemented job-specific resume strategy and claim-ledger enforcement stripping unsupported claims, filler words, and unconfirmed skills (`app/resume/strategy.py`).
- [x] Implemented single-column ATS-friendly DOCX and PDF resume pair generator (`Company_Role_Shiva_Resume.docx/.pdf`) with metadata kept outside body text (`app/resume/generator.py`).
- [x] Implemented ATS layout, PDF/DOCX extraction consistency, and factual-integrity validator (`app/resume/validator.py`).
- [x] Wired Phase 5 resume generation and validation-triggered regeneration into `app/agent/runner.py`.
- [x] Verified full Phase 5 `pytest` test suite (44/44 passed) and CLI mock generation (`generated_pdf: 3`, `generated_docx: 3`, `validation_failures: 0`).

## Completed Tasks (Phase 6)

- [x] Extracted shared single-column PDF writer helper (`app/utils/pdf_writer.py`) and added `ApplicationGuide`, `ReportEntry`, and `GeneratedReportArtifacts` models.
- [x] Implemented company-specific manual application guide generator (`app/application/guide.py`) with explicit deadline extraction, uncertainties, and manual-only policy.
- [x] Implemented HTML and PDF internship report generator (`app/reports/report_builder.py`) supporting full, partial (`< 3`), and no-match (`0`) runs without fabricating listings.
- [x] Wired per-job guide generation and weekday HTML/PDF report output into `app/agent/runner.py`.
- [x] Verified full Phase 6 `pytest` test suite (48/48 passed) and CLI mock report generation (`Reports/Monday/*.html` and `*.pdf`).

## Completed Tasks (Phase 7)

- [x] Added Phase 7 models — `JobSkillDemand`, `RoleDemandSnapshot`, `SkillGap`, `LearningRoadmapStep`, `LearningRoadmap`, `ResumeEvolutionReport`, `LearningProgress`, `EvolutionArtifacts` — and extended `SkillTrend` with separate required/preferred/mentioned counts plus employer counts (`app/database/models.py`).
- [x] Implemented deterministic skill normalisation with canonical aliases, display names, list de-duplication, and conservative text extraction that avoids JavaScript/Java-style false positives (`app/evolution/skill_normalizer.py`).
- [x] Implemented UTC-safe rolling-window resolution (`app/evolution/time_window.py`).
- [x] Implemented deduplicated job skill-demand records, role segmentation, mandatory-vs-preferred aggregation, role snapshots, location summaries, and sample-size tracking (`app/evolution/demand.py`).
- [x] Implemented evidence-based gap classification, recurring-demand thresholding (default 2 unique jobs), priority scoring, curated non-fabricated learning/evidence plans, roadmap generation, and per-job evolution notes (`app/evolution/gaps.py`).
- [x] Implemented private user-confirmed learning progress storage with mandatory `user_confirmed_at` and evidence requirements for Implemented/Demonstrated statuses; progress is never advanced automatically (`app/evolution/progress.py`).
- [x] Implemented Resume Evolution report assembly, short snapshot text, full Markdown renderer, previous-report comparison for Friday summaries, and Markdown/JSON artifact persistence under `generated/Resume-Evolution/` (`app/evolution/report.py`).
- [x] Added Phase 7 settings (`EVOLUTION_WINDOW_DAYS`, `EVOLUTION_MIN_UNIQUE_JOBS_FOR_GAP`, `EVOLUTION_MAX_ROADMAP_STEPS`, `LEARNING_PROGRESS_PATH`) with validation and safe-summary fields (`app/config/settings.py`, `.env.example`).
- [x] Wired Resume Evolution into the pipeline after matching and before resume generation, with failure isolation so evolution errors never break the internship run; added `evolution_trend_count`/`evolution_gap_count` run counts (`app/agent/runner.py`, `app/utils/run_context.py`).
- [x] Added the `--learning-progress-file` CLI flow with explicit-confirmation/evidence validation and exit code 4 on invalid progress input (`app/main.py`).
- [x] Added Phase 7 unit and integration tests covering aliasing/de-duplication, duplicate-source weighting, rolling windows, required-vs-preferred counts, single-listing exclusion, gap ranking, progress confirmation rules, Markdown/snapshot safety, role segmentation, no-evidence behaviour, per-job notes, previous-report comparison, runner integration, and CLI progress import (`tests/test_evolution_phase7.py`).
- [x] Verified full `pytest` suite (63/63 passed) and CLI mock run generating `generated/Resume-Evolution/*.md` and `*.json` with 3 unique jobs / 3 employers, 14 trends, and 0 gaps.

## Completed Tasks (Phase 8)

- [x] Added Phase 8 models — `JobProcessingStatus`, `JobHistoryRecord`, `HistoryRunRecord`, `JobHistory`, `DeliveryStatus`, `DeliveryFileResult`, `DeliveryChannelResult`, `DeliveryResult` — and `RunRecord.delivery_status` (`app/database/models.py`).
- [x] Implemented a durable, PII-free job-history document with a local atomic JSON backend, a disabled/null backend, and a GitHub Contents backend using blob-SHA optimistic concurrency, merge-on-conflict retries, and run audits (`app/database/history.py`, `state/job_history.json`).
- [x] Implemented cross-run duplicate suppression that only skips successfully delivered (`REPORTED`) jobs within `JOB_HISTORY_DEDUPE_DAYS`; failed deliveries stay retryable and closed/rejected listings are never suppressed (`find_history_record`, `partition_previously_reported`, `JobHistoryService`).
- [x] Added Phase 8 settings and safe summaries — `JOB_HISTORY_BACKEND`, `JOB_HISTORY_PATH`, `JOB_HISTORY_DEDUPE_DAYS`, `GITHUB_REPOSITORY`, `GITHUB_TOKEN`, `GITHUB_HISTORY_*`, `DELIVERY_ENABLED`, `GMAIL_MAX_RETRIES`, and Google Workspace fields (`app/config/settings.py`, `.env.example`).
- [x] Implemented lazy Google OAuth credential loading with minimum `drive.file` + `gmail.send` scopes, so mock tests require no Google packages (`app/storage/google_auth.py`).
- [x] Implemented idempotent Google Drive folder creation and per-file uploads across `Reports/<Weekday>`, `Tailored-Resumes/<Company_Role>`, `Application-Guides`, `Application-Tracker`, `Resume-Evolution`, plus reserved root folders (`app/storage/drive_client.py`).
- [x] Implemented Gmail HTML + plain-text report delivery with Drive-link rewriting, PDF attachment, transient-error retries, and safe permanent-failure reporting (`app/notifications/gmail_client.py`).
- [x] Implemented delivery orchestration with per-artifact failure isolation, PII-free tracker CSV generation, run-level `success`/`partial`/`failed`/`skipped` status, and durable failure notes (`app/storage/delivery.py`).
- [x] Wired discovery/verification/recommendation/generation/reporting states into durable history, injected optional Drive/email clients for tests, and added `--show-job-history` / `--job-history-file` CLI flows (`app/agent/runner.py`, `app/main.py`, `app/utils/run_context.py`).
- [x] Added Phase 8 unit and integration tests covering local persistence across repository instances, GitHub conflict retry/merge, duplicate windows, re-verification status retention, backend auto-selection, CLI history output, binary-safe email attachments, transient Gmail retries, organized Drive uploads, Drive partial failure, Gmail failure, total delivery failure/retryability, and two-run end-to-end deduplication (`tests/test_storage_delivery_phase8.py`).
- [x] Added one-time OAuth helper and complete Google Drive/Gmail setup documentation (`scripts/google_oauth_setup.py`, `docs/google-workspace-setup.md`).
- [x] Verified full `pytest` suite (76/76 passed) and manual two-run mock check: run 1 generated 3 resumes and 14 Drive uploads; run 2 skipped 3 previously delivered jobs, generated no resumes, and sent a no-new-match report.

## Completed Tasks (Phase 9)

- [x] Created production GitHub Actions workflow (`.github/workflows/internship-agent.yml`) scheduled Monday/Wednesday/Friday at `0 2 * * 1,3,5` (02:00 UTC / 07:30 Asia/Kolkata) with `workflow_dispatch`, documented schedule-delay caveat, and no promise of exact-minute execution.
- [x] Configured least-privilege `permissions: contents: write` only, fixed concurrency group `ai-internship-agent` with `cancel-in-progress: false`, and bounded timeouts (20-minute job, 15-minute agent run, 5-minute install/preflight steps).
- [x] Workflow sequence: shallow private-repo checkout with `persist-credentials: false`; Python 3.11 with pip cache; safe bounded dependency install via `python -m pip install --no-input -r requirements.txt` (no `--upgrade`); secret/value-safe preflight; `--validate-config`; `--show-job-history` verification; existing `python -m app.main` agent entry point with exit-code propagation; always-run sanitized diagnostics artifact upload; failure annotation/step summary.
- [x] Added Phase 9 deployment helpers: `app/deployment/preflight.py` (validates required secrets, OAuth token structure/scopes, GitHub repository/token and GitHub history backend selection without printing values) and `app/deployment/diagnostics.py` (writes PII-free `diagnostics/run_summary.json` and step summary, redacting secrets, OAuth token fields, and recipient email).
- [x] Hardened secret redaction: added GitHub token patterns (`ghp_`, `gho_`, `ghs_`, `ghu_`, `ghr_`, `github_pat_`) to structured log redaction; `Settings.get_secret_values()` now extracts nested OAuth credential fields for redaction; CLI final run-record output is redacted; recipient email is included in redaction; workflow diagnostics never upload generated resumes/reports/logs.
- [x] Configured workflow environment for live deployment (`MOCK_MODE=false`, `APP_ENV=production`, `JOB_HISTORY_BACKEND=github`, JSON logs) and passed required GitHub Secrets (`GEMINI_API_KEY`, `FIRECRAWL_API_KEY`, `GOOGLE_OAUTH_TOKEN_JSON`, `GMAIL_RECIPIENT_EMAIL`) plus automatic `GITHUB_TOKEN`/`GITHUB_REPOSITORY` and optional repository variables (`DELIVERY_ENABLED`, `GOOGLE_DRIVE_ROOT_FOLDER`, `GMAIL_MAX_RETRIES`, `GITHUB_HISTORY_BRANCH`, `JOBS_PER_REPORT`) only to the steps that need them.
- [x] Added `tests/test_deployment_phase9.py` covering workflow YAML validity, cron/manual triggers, exact permissions, concurrency/no-cancel, timeouts, step ordering and exit-code propagation, failure annotations/native notifications, secret/PII hygiene, requirements/PyYAML availability, preflight accept/reject cases without secret leakage, live config validation offline, GitHub Contents history backend read/write with workflow env, sanitized diagnostics payload/artifact/CLI, and CLI run-output redaction.
- [x] Added `PyYAML>=6.0,<7.0` to test dependencies and ignored local `diagnostics/` output; documented deployment architecture, secrets/variables, first manual run, log/artifact inspection, and troubleshooting in `README.md`, `docs/architecture.md`, and `docs/google-workspace-setup.md`.
- [x] Verified full `pytest` suite (103/103 passed; 76 prior + 27 Phase 9 tests), `pip install --dry-run -r requirements.txt` resolution, and workflow YAML parsing/validation. Actual cloud execution in GitHub Actions remains a manual setup step.

---

## Completed Tasks (Phase 10)

- [x] Re-ran the complete automated suite from a clean tree: **170 passed** (166 pre-existing + 4 new regression tests for UTF-8 BOM tolerance). `python -m compileall -q app` also succeeds.
- [x] Ran the full mock pipeline twice in an isolated temporary directory with local history: run 1 discovered 6 leads, deduplicated 5, verified 3, recommended 3, generated 3 PDF + 3 DOCX resumes, 3 application guides, an HTML/PDF report, and a Resume Evolution report (14 trends), with 0 validation failures, 0 delivery failures, and 0 errors; run 2 skipped all 3 previously delivered jobs, generated no resumes, made 0 Gemini calls, and delivered a no-new-match report.
- [x] Validated CLI flows and exit codes: `--validate-config` (0), `--show-job-history` (0, PII-free counts), `--build-identity` (0), `--resume-file` (0; synthetic PII stripped; missing file → 3), `--learning-progress-file` (0; invalid confirmation → 4), and invalid configuration → 2.
- [x] Validated security and failure handling offline: preflight accepts a structurally valid live environment without network calls and rejects missing/malformed sender, recipient, OAuth scopes, repository, token, and history backend; diagnostics output and run logs contain no API keys, tokens, or email addresses; delivery retry/partial/idempotency and history-redaction tests pass.
- [x] Validated the workflow: YAML parses with only `schedule` + `workflow_dispatch`, `permissions: contents: write` only, serialized concurrency with no cancellation, bounded timeouts, and all third-party actions pinned to full commit SHAs verified against the upstream repositories.
- [x] Hardened Windows input handling found during validation: UTF-8 BOM is now tolerated for the `.env` fallback parser, learning-progress JSON, and plain-text resumes (`utf-8-sig`), with regression tests.
- [x] Confirmed repository hygiene: no tracked secrets, PDF/DOCX files, ignored credential files, or generated artifacts; `state/job_history.json` remains an empty baseline; validation introduced only the intentional BOM tests, source hardening, and documentation updates.
- [x] Final Phase 10 verdict: **PASS** — the pipeline, delivery/history semantics, security controls, and CI workflow are validated offline and ready for a first live GitHub Actions run once repository secrets/variables and Google OAuth are configured.

---

## Maintenance Updates

### Firecrawl v2 Migration (2026-12-18)

- [x] Upgraded `requirements.txt` from `firecrawl-py>=1.0,<2.0` to `firecrawl>=4.63,<5.0` and migrated `app/discovery/firecrawl_client.py` from the retired v1 SDK/API (`FirecrawlApp`, `scrape_url`, `/v1`) to the supported v2 SDK (`Firecrawl.search` / `Firecrawl.scrape`) and `/v2` REST fallback (`/v2/search`, `/v2/scrape`).
- [x] Added typed discovery failures: HTTP 410 raises `DiscoveryEndpointRetiredError` with a diagnostic message and no retry; HTTP 401 maps to auth errors, 402/429 to quota errors, 5xx/transport failures to request errors, and malformed payloads to response errors instead of silently returning empty discovery. HTTP 403 scrape blocking remains `UNVERIFIED`; HTTP 403 search is an explicit error.
- [x] Surfaced discovery failures in run history (`discovery_endpoint_retired`, `discovery_error`) and added last-run error count/categories to the job step summary. The CLI exits `1` when discovery errors are recorded.
- [x] Expanded offline tests for v2 SDK/REST contracts, empty and malformed responses, HTTP 410 no-retry behavior, transient failures/retries, deduplication/normalization, call budgets, runner error history, and diagnostics summary. `python -m pytest -q` reports **196 passed**; `python -m compileall -q app`, `python -m pip check`, and the two-run mock E2E also pass.

### Gemini Structured-Output Schema Fix (2026-12-18)

- [x] Diagnosed live Gemini HTTP 400 `INVALID_ARGUMENT` failure: passing `JobAnalysisResult` as `response_schema` caused `google-genai` 1.75.0 to serialize `"additional_properties"` (and snake_case schema metadata) under `generationConfig.responseSchema`, which the Gemini API rejects.
- [x] Added deterministic Gemini JSON Schema sanitizer (`app/intelligence/gemini_schema.py`): inlines `$defs`/`$ref`, converts nullable `anyOf: [T, null]` to `"type": [T, "null"]`, removes unsupported `additionalProperties`/`additional_properties`, `default`, and other unsupported keywords, and preserves required fields, types, enums, bounds, titles, and descriptions.
- [x] Wired the sanitized schema through `response_json_schema` in the SDK path and `generationConfig.responseJsonSchema` in the REST fallback, keeping `responseMimeType="application/json"`, `temperature=0.1`, model configuration, non-PII prompt, and per-run call budgets unchanged.
- [x] Added typed Gemini failures (`IntelligenceAPIError`, `IntelligenceSchemaError`, `IntelligenceResponseError`): permanent HTTP 400 schema/request failures are non-retryable with safe diagnostics, auth failures remain non-retryable, transient 408/429/5xx/transport failures use bounded exponential-backoff retries, 429 exhaustion maps to `IntelligenceQuotaError`, malformed/empty/invalid-schema responses raise without fabricating analyses, and API keys are scrubbed from error details.
- [x] Surfaced Gemini failures in runner error history/logging under explicit categories (`intelligence_schema_error`, `intelligence_response_error`, `intelligence_api_error`, `quota_exceeded`, `auth_error`); CLI exits non-zero on recorded errors.
- [x] Added `tests/test_gemini_structured_output.py` covering Gemini schema compatibility/absence of unsupported fields, required/type/description/bounds preservation, SDK and REST valid structured outputs, malformed/empty/invalid payloads, permanent 400 no-retry, non-schema 400 handling, transient 5xx/429 retries and exhaustion, auth no-retry, secret redaction, and runner failure recording without generated fake resumes.
- [x] Verified offline: `python -m pytest -q` reports **212 passed**; `python -m compileall -q app`, `python -m pip check`, `git diff --check`, and the two-run mock E2E pipeline pass. Updated `README.md`, `docs/architecture.md`, and `PROJECT_STATUS.md`.

---

## Open Decisions to Confirm Before / During Upcoming Phases

See PRD Section 19:
1. **Paid vs unpaid internships**: Currently defaults to `PREFER_PAID_INTERNSHIPS=true` and `INCLUDE_UNPAID_IF_LABELLED=true`. Confirm whether unpaid roles should be excluded completely.
2. **Minimum stipend**: Currently unspecified (no invented floor).
3. **Relocation**: Hyderabad / Remote India / Bengaluru prioritised; confirm willingness to relocate to other Indian cities.
4. **Resume page length**: Prefer concise 1-page resume when content fits, allow 2 pages if needed for readability.
5. **Skill proficiency levels**: Confirm exact proficiency ratings before Phase 3/4 scoring and Resume Evolution baseline.
6. ~~**GitHub durable storage choice (Phase 8)**: Confirm preferred free-tier durable persistence.~~ Resolved: `state/job_history.json` committed through the GitHub Contents API (free, private, cross-run, merge-on-conflict). A local JSON backend remains for development/tests.

---

## Blockers / Environment Notes

- `pip.exe` is blocked by Windows Application Control policy in this environment; `python -m pip` should be used instead.
- `pydantic`, `pytest`, and (after Phase 9 test dependency addition) `PyYAML` are available locally in Python 3.11.7; Phase 2+ packages (`python-docx`, `reportlab`, `google-genai`, `firecrawl`, `google-api-python-client`, etc.) are listed in `requirements.txt` and the workflow installs them (local environment verified with `firecrawl 4.63.0`). Mock tests do not require Google packages because imports are lazy; live Drive/Gmail delivery requires them (`python -m pip install -r requirements.txt`).
- Repository status: this project is initialized as a git repository with remote `origin` (`shivakomalmalyala06/AI-Internship-Hunting-Agent`) and the hardening commit `fbcd166` on `main`. Phase 10 validates the workflow and all code paths offline; the first live GitHub Actions run is still manual: add the required Actions secrets/variables (see `README.md` and `docs/google-workspace-setup.md`), confirm Actions workflow permissions allow `contents: write` (or set `GITHUB_HISTORY_BRANCH`), generate the Google OAuth token locally, then trigger **Actions → Internship Agent (Scheduled Run) → Run workflow**. Secrets cannot be configured from this workspace.
- Phase 8 live delivery still requires manual Google Cloud OAuth setup and the GitHub secrets `GOOGLE_OAUTH_TOKEN_JSON` and `GMAIL_RECIPIENT_EMAIL` (plus the `GMAIL_SENDER_EMAIL` repository variable); preflight also requires `GEMINI_API_KEY` and `FIRECRAWL_API_KEY` for live runs. See `docs/google-workspace-setup.md`.
- Known non-blocking nuance (validated, not fixed by design): if a run's Gmail step succeeds and Drive then fails, a later retry that still fails on Drive reports aggregate status `failed` rather than `partial`. Verified behavior: jobs stay `GENERATED` and retryable, the existing Gmail timestamp is preserved, exactly one email is ever sent, and the next successful Drive retry marks all jobs `REPORTED`. This is a status-label nuance only and does not lose data or duplicate delivery.
