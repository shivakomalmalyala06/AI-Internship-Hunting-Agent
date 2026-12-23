# Architecture Overview

## Design Principles

1. **Deterministic Rules Before AI Calls**: Normalize, deduplicate, and filter hard eligibility mismatches in Python before invoking Gemini to protect free-tier quotas.
2. **Strict Separation of Interfaces & Implementations**: Discovery (`DiscoveryClient`) and AI analysis (`LLMClient`) use Python `Protocol` interfaces so mock clients and live clients are interchangeable.
3. **Evidence-Grounded Output**: Every candidate skill, project state, and resume claim traces back to a verified source (`CandidateProfile`, `SkillEvidence`, `ClaimLedger`).
4. **Secret-Safe by Default**: Configuration never prints raw keys, logs pass through a redaction filter, and `.gitignore` excludes all local credentials, resumes, and generated artifacts.
5. **Durable Cloud State**: `app/database/history.py` stores job history in a GitHub-tracked JSON document through the Contents API, so separate GitHub Actions runs share state without a paid database or runner-local SQLite assumptions.

## Module Responsibilities

| Package | Responsibility | Target Phase |
| --- | --- | --- |
| `app/config/` | Settings loading, `.env` parsing, preference & secret validation | Phase 1 |
| `app/utils/` | Structured logging, secret redaction, `run_id` & run summary tracking | Phase 1 |
| `app/database/` | Core Pydantic models (PRD Section 11) and persistence layer | Phase 1 (models), Phase 8 (storage) |
| `app/discovery/` | Firecrawl search/scrape interface, mock client, employer verification | Phase 1 (mock), Phase 2 (live) |
| `app/intelligence/` | Gemini structured analysis interface, mock client, quota tracking | Phase 1 (mock), Phase 4 (live) |
| `app/agent/` | End-to-end orchestration and CLI execution | Phase 1 (smoke), Phase 2–10 (full) |
| `app/matching/` | Deterministic eligibility rules & 100-point fit scoring | Phase 4 |
| `app/resume/` | Master resume parser, `SHIVA_PROFESSIONAL_IDENTITY.md`, claim ledger, DOCX/PDF generator & ATS validator | Phase 3 & 5 |
| `app/application/` | Company-specific manual application instructions | Phase 6 |
| `app/evolution/` | Market skill aggregation, gap analysis & learning roadmap | Phase 7 |
| `app/reports/` | HTML & PDF internship reports and empty/partial run reports | Phase 6 |
| `app/storage/` | Google Drive folder management, artifact upload & delivery orchestration | Phase 8 |
| `app/notifications/` | Gmail HTML report & Drive link delivery | Phase 8 |
| `app/deployment/` | CI preflight secret/config checks and sanitized diagnostics writer | Phase 9 |

## Gemini Structured Output & Failure Handling

- **Schema path**: `app/intelligence/gemini_schema.py` converts Pydantic's
  `model_json_schema()` into a self-contained Gemini-compatible JSON Schema subset.
  It inlines `$defs`/`$ref`, converts nullable `anyOf: [T, null]` to
  `"type": [T, "null"]`, drops unsupported keywords (`additionalProperties`,
  `additional_properties`, `default`, etc.), and preserves required fields, types,
  enums, bounds, titles, and descriptions. The schema is sent via
  `response_json_schema` in the SDK path and `generationConfig.responseJsonSchema`
  in the REST fallback; the application still validates every response locally with
  `JobAnalysisResult`.
- **Permanent vs transient failures**: `GeminiClient` maps HTTP 400 schema/request
  errors to non-retryable `IntelligenceSchemaError`/`IntelligenceAPIError`, and auth
  errors (401/403) to non-retryable `IntelligenceAuthError`. Transient 408/429/5xx
  and transport failures use bounded exponential-backoff retries; exhausted 429s
  map to `IntelligenceQuotaError`. Malformed, empty, or schema-invalid responses
  raise `IntelligenceResponseError` and never produce fabricated analysis.
- **Diagnostics & redaction**: error details are normalized and bounded, and the
  configured Gemini API key is scrubbed before messages reach logs, run history, or
  CLI output. `app/agent/runner.py` records Gemini failures under explicit categories
  (`intelligence_schema_error`, `intelligence_response_error`,
  `intelligence_api_error`, `quota_exceeded`, `auth_error`) and the CLI exits
  non-zero when run errors are recorded.

## Resume Evolution (Phase 7)

`app/evolution/` is deliberately split into small, deterministic modules:

- `skill_normalizer.py` — canonical skill aliases/display names and conservative text extraction.
- `time_window.py` — UTC-safe rolling-window resolution.
- `demand.py` — deduplicated job demand records, role segmentation, required/preferred/mentioned aggregation, role snapshots, and location summaries.
- `gaps.py` — candidate-status classification, recurring-gap thresholding, priority scoring, curated learning/evidence plans, roadmap generation, and per-job evolution notes.
- `progress.py` — private JSON progress storage that accepts updates only with explicit `user_confirmed_at`; Implemented/Demonstrated statuses also require evidence text.
- `report.py` — report assembly, short snapshot text, previous-report comparison for Friday summaries, Markdown rendering, and Markdown/JSON persistence under `generated/Resume-Evolution/`.

Safety rules enforced by design:

1. Demand counts deduplicate by `job_id` and always report the unique-job/employer sample size and date window.
2. Required and preferred skills are counted separately; preferred-only demand is not presented as mandatory eligibility.
3. A skill is recommended as a learning priority only when it recurs across the configured minimum number of unique verified jobs (default 2).
4. Resume Evolution is read-only with respect to `CandidateProfile` and resume generation. It never adds skills to a resume or profile.
5. Learning progress is never advanced automatically; only the user can confirm status and evidence.
6. Evolution failures are isolated in the runner and never break discovery, matching, resume generation, or reporting.

## Persistent Storage & Delivery (Phase 8)

GitHub Actions runners are ephemeral. A runner-local SQLite file or JSON file is not
durable across workflow runs, so the durable state of record is a versioned JSON
document committed to the repository:

- **`state/job_history.json`** — tracked, PII-free history of job fingerprints,
  verification/processing status, first/last-seen timestamps, report IDs, Drive
  links, and compact run audits. Error strings are redacted (secrets, email
  addresses, candidate-name/redaction terms, generated resume filenames) and
  truncated while structured error categories are retained. Retention pruning
  (`JOB_HISTORY_RETENTION_DAYS`, default 365, `0` disables) removes only stale,
  never-reported discovery/rejected records and always preserves reported/delivered
  jobs, links/artifacts, notes, failures, and active application records.
- **Local backend** (`JOB_HISTORY_BACKEND=local`) — atomic JSON writes for local
  development and tests. It is explicitly *not* durable in GitHub Actions.
- **GitHub Contents backend** (`github`) — reads the file blob and writes with its
  SHA. A stale SHA returns `409`/`422`; the repository reloads the latest document and
  re-applies the update, so concurrent workflow runs merge instead of overwriting.
  No paid service is required.
- **Disabled backend** — used for mock/unit tests unless persistence is explicitly
  requested, keeping test runs order-independent.

Lifecycle statuses are `DISCOVERED → VERIFIED_OPEN/CLOSED/UNVERIFIED/REJECTED →
RECOMMENDED → GENERATED → REPORTED`. A job is suppressed only when it was
successfully delivered (`REPORTED`) inside `JOB_HISTORY_DEDUPE_DAYS`. Failed
deliveries stay `GENERATED` and are retried; closed/rejected listings are never
suppressed, so a genuinely re-opened role can be reported again.

Delivery is deliberately ordered and failure-isolated:

1. `app/storage/drive_client.py` creates/finds the PRD folder structure and uploads
   each artifact by name (idempotent updates). Transient Drive failures (HTTP
   429/5xx, timeouts) are retried with capped exponential backoff; folder/file
   operations re-check by name on each retry so retries remain idempotent and never
   duplicate artifacts. A failed file does not stop others.
2. `app/notifications/gmail_client.py` builds an HTML + plain-text email using the
   validated configured `GMAIL_SENDER_EMAIL` (required when delivery is enabled;
   must be the authenticated Gmail account or a verified send-as alias), rewrites
   resume/report references to Drive links where available, and attaches the report
   PDF. With the least-privilege `gmail.send` scope it never calls `users.getProfile`
   or `users.settings.sendAs.list`; Gmail enforces sender authorization at send time,
   and a rejected From address is reported as a sanitized, non-retryable configuration
   error. Transient Gmail errors are retried; other permanent errors are returned
   safely.
3. `app/storage/delivery.py` aggregates per-channel/per-file results. Local artifacts
   are never deleted. The runner records `success`, `partial`, `failed`, or `skipped`
   in `RunRecord.delivery_status` and in durable history.

In mock mode, in-memory Drive/Gmail clients are used, so tests never contact Google
and require no Google packages. Live credentials are loaded lazily from the
`GOOGLE_OAUTH_TOKEN_JSON` secret with only `drive.file` and `gmail.send` scopes.
See `docs/google-workspace-setup.md` for the one-time OAuth flow.

## GitHub Actions Deployment (Phase 9)

`.github/workflows/internship-agent.yml` is the production scheduler. It is intentionally
thin and reuses the existing CLI entry point (`python -m app.main`) instead of duplicating
agent logic.

- **Triggers**: cron `0 2 * * 1,3,5` (Monday/Wednesday/Friday, 02:00 UTC ≈ 07:30
  Asia/Kolkata) and `workflow_dispatch`. GitHub Actions can start scheduled runs several
  minutes late during peak load; exact-minute execution is not promised.
- **Permissions**: exactly `contents: write`, used only for GitHub Contents API commits to
  `state/job_history.json`. No other scopes are requested.
- **Concurrency**: one fixed workflow-level group (`ai-internship-agent`) with
  `cancel-in-progress: false`. Manual and scheduled runs queue behind an active run rather
  than overlapping. The history backend's blob-SHA optimistic concurrency remains a second
  layer of protection.
- **Execution sequence**:
  1. `actions/checkout` pinned to a full commit SHA (private repo,
     `persist-credentials: false`, shallow fetch).
  2. `actions/setup-python` pinned to a full commit SHA (Python 3.11, pip cache) and
     bounded dependency install from
     `requirements.txt` via `python -m pip install --no-input -r requirements.txt`
     (no `--upgrade`, no paid services).
  3. `python -m app.deployment.preflight`: validates that `MOCK_MODE=false`, `GEMINI_API_KEY`,
     `FIRECRAWL_API_KEY`, delivery secrets (`GOOGLE_OAUTH_TOKEN_JSON` with authorised-user
     fields and `drive.file` + `gmail.send` scopes, `GMAIL_RECIPIENT_EMAIL` and
     `GMAIL_SENDER_EMAIL` when delivery is enabled), optional retry/retention variable
     ranges, `GITHUB_TOKEN`/`GITHUB_REPOSITORY`, and a durable `github`/`auto` history
     backend are present. It also constructs credentials through the shared loader
     (refreshing only when the access token is missing or expired) so revoked or
     unrefreshable tokens fail before quota is spent. It prints only check names/status
     and fixed safe error text, never values or raw provider payloads.
  4. `python -m app.main --validate-config`: existing configuration validation + redacted
     summary, after secrets are passed only to the steps that need them.
  5. `python -m app.main --show-job-history` with the workflow-forced GitHub backend:
     proves history read access before spending Firecrawl/Gemini quota.
  6. `python -m app.main` with `MOCK_MODE=false`, `APP_ENV=production`, JSON logs, and the
     required secrets plus automatic `GITHUB_TOKEN`/`GITHUB_REPOSITORY`. The shell captures
     the process exit code into `AGENT_EXIT_CODE` and re-exits with it, so failed validation,
     quota/auth errors, delivery failures, or history-write errors fail the job.
  7. `python -m app.deployment.diagnostics` (`if: always()`): writes
     `diagnostics/run_summary.json` and appends the step summary. Only workflow context,
     agent exit code, selected aggregate history fields (counts, quota/delivery status,
     history skip count, and an error count — never raw error text), and a redacted backend
     status/error note are included; nested OAuth fields and configured secrets are
     scrubbed. Candidate data, generated resumes/reports, email addresses, raw logs, and
     credentials are never uploaded.
  8. `actions/upload-artifact` pinned to a full commit SHA (`if: always()`): uploads
     only `diagnostics/` (14-day retention), with `if-no-files-found: ignore`.
  9. `if: failure()`: emits a GitHub error annotation and failure note in the step summary;
     GitHub's native failure notifications follow the repository owner's GitHub
     notification settings (scheduled-run failures notify the user who last modified the
     workflow). No external notification service or extra credential is used.
- **Secret handling**: repository secrets are referenced only via `${{ secrets.* }}` env
  entries on the preflight and agent steps (and `GITHUB_TOKEN` on history/diagnostics steps);
  optional settings come from repository variables. Structured logs redact API token
  patterns, configured secret values, nested Google OAuth token fields, configured
  sender/recipient email addresses, candidate-name terms, and generated resume filenames;
  the CLI's final run-record JSON is redacted again before printing, and
  `--show-job-history` omits raw historical error strings.
- **Failure semantics preserved from Phases 6–8**: the agent still produces local HTML/PDF
  reports for empty/partial runs; total delivery failure leaves jobs `GENERATED` (retryable)
  and never marks them `REPORTED`; partial delivery is recorded with `delivery_failures` and
  fails the workflow via the agent's error list. A history-write error is recorded and fails
  the workflow rather than silently losing deduplication state.
- **Testing boundary**: Phase 9 tests parse the actual YAML, validate trigger/permission/
  concurrency/timeout/secret placement, run preflight and config validation offline, exercise
  the GitHub Contents backend against an in-memory fake transport, and assert diagnostics and
  CLI output contain no sentinel secrets or PII. No test contacts Gmail, Drive, Gemini,
  Firecrawl, or GitHub.

## End-to-End Validation (Phase 10)

Phase 10 validates the assembled system without contacting live services:

- **Automated suite**: `python -m pytest -q` -> 228 passed, covering the end-to-end runner,
  mocked Drive/Gmail delivery, partial-retry recovery, history merge/retention, redaction,
  preflight, workflow parsing, Firecrawl v2 contracts/error handling, OAuth hardening and
  delivery configuration error classification, and Gemini structured-output schema
  compatibility/error handling.
- **Gemini structured output**: the live client sends a sanitized Gemini-compatible JSON
  Schema via `response_json_schema` (SDK and REST), never `additional_properties`; permanent
  HTTP 400 schema errors are surfaced without retries, transient 429/5xx/transport errors
  retry with bounded backoff, and malformed/empty responses raise without fake analysis.
- **Firecrawl v2 discovery**: the live client uses the `firecrawl` v2 SDK (`Firecrawl.search` /
  `Firecrawl.scrape`) or the `/v2` REST fallback, never legacy v1 endpoints. HTTP 410 raises
  `DiscoveryEndpointRetiredError` without retry and is surfaced in run history and the job
  step summary; malformed or failed responses raise instead of returning empty discovery.
- **Two-run mock pipeline**: in an isolated output directory, run 1 produced 3 tailored
  PDF + DOCX resume pairs, 3 application guides, an HTML/PDF report, a Resume Evolution
  report, and 14 mock Drive uploads; run 2 skipped the 3 delivered jobs, generated no
  resumes, made 0 Gemini calls, and delivered a no-new-match report. This confirms
  discovery -> verification -> filtering -> matching -> evolution -> generation ->
  reporting -> delivery -> history deduplication end to end.
- **CLI and failure paths**: configuration validation (exit 0/2), job-history inspection,
  identity/profile build, resume parsing with PII stripping (exit 3 for missing files),
  and confirmed learning-progress import (exit 4 for invalid progress).
- **Security/CI audit**: preflight and diagnostics are value-free; logs and history redact
  secrets/PII; the workflow uses only `schedule`/`workflow_dispatch`, `contents: write`,
  serialized concurrency, bounded timeouts, and full-SHA action pins; no credentials,
  PDFs/DOCX, or generated artifacts are tracked.
- **Windows input hardening**: `.env` fallback parsing, learning-progress JSON, and
  plain-text resumes accept a UTF-8 BOM (`utf-8-sig`), so files saved by Windows
  PowerShell or Notepad load correctly.

The first live Google/GitHub run remains a manual operational step (secrets, OAuth consent,
workflow permissions); no live API calls are made by the validation suite.
