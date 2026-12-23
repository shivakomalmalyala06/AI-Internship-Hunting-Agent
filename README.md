# AI Internship Hunting Agent

A modular, cloud-ready Python agent that discovers software-development internships, verifies listings against official employer sources, evaluates eligibility and fit against a verified candidate profile, generates ATS-friendly PDF and DOCX resumes, prepares manual application guides, tracks skill gaps via Resume Evolution, and delivers reports through Gmail and Google Drive.

> **Current Implementation Status**: **Phase 10 Complete** (end-to-end validation: 228 passing tests, two-run mock pipeline, CLI failure-path checks, workflow/security audit, and UTF-8 BOM input hardening). Production GitHub Actions deployment is configured for Monday/Wednesday/Friday at 02:00 UTC plus manual `workflow_dispatch`, with durable GitHub-hosted history and sanitized run diagnostics. Phases 0–9 remain complete. Maintenance fixes cover Firecrawl v2 discovery, Gemini structured-output schema compatibility, and Google Drive/Gmail OAuth credential validation and delivery error reporting.
>
> **Safety & Automation Boundary**: Never auto-applies to internships, never sends recruiter messages, and never invents candidate facts. Resume Evolution never edits resumes/profiles and never advances learning progress without explicit user confirmation.

---

## Architecture Overview

```text
AI-Internship-Hunting-Agent/
├── app/
│   ├── main.py              # CLI entry point (python -m app.main)
│   ├── agent/               # Pipeline runner & orchestration
│   ├── config/              # Pydantic settings, .env loader & validation
│   ├── discovery/           # Firecrawl client interface & mock discovery
│   ├── intelligence/        # Gemini client interface & mock job analysis
│   ├── matching/            # Deterministic filtering & fit scoring (Phase 4)
│   ├── resume/              # Resume parsing, claim ledger & DOCX/PDF (Phase 3/5)
│   ├── application/         # Company-specific application guides (Phase 6)
│   ├── evolution/           # Resume Evolution skill trends & roadmap (Phase 7)
│   ├── reports/             # HTML/PDF job & evolution reports (Phase 6)
│   ├── storage/             # Google Drive artifact storage & delivery (Phase 8)
│   ├── notifications/       # Gmail notification delivery (Phase 8)
│   ├── database/            # Models & durable job-history repository (Phase 8)
│   ├── deployment/          # CI preflight & sanitized diagnostics helpers (Phase 9)
│   └── utils/               # Structured logging, secret redaction & run context
├── data/
│   ├── sample_jobs/         # Synthetic job fixtures (zero PII)
│   └── schemas/             # JSON Schemas for core data entities
├── docs/                    # Architecture & Google Workspace setup docs
├── generated/               # Private generated resumes/reports (gitignored)
├── scripts/                 # One-time local OAuth helper
├── state/job_history.json   # Tracked, PII-free durable job history (private repo)
├── tests/                   # Unit & integration tests (pytest)
├── .github/workflows/       # GitHub Actions scheduler (Phase 9)
├── .env.example             # Environment variable template
├── .gitignore               # Protects secrets, resume, OAuth tokens & outputs
├── requirements.txt         # Python dependencies
├── PROJECT_REQUIREMENTS.md  # Requirements baseline from PRD
└── PROJECT_STATUS.md        # Live phase & task tracker
```

---

## Windows Setup Instructions (PowerShell)

### 1. Prerequisites

- **Python 3.11+** (`python --version`)
- **Git** (`git --version`)

### 2. Create & Activate a Virtual Environment

```powershell
cd C:\Users\shiva\.gemini\antigravity\scratch\AI-Internship-Hunting-Agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

> If PowerShell blocks script execution, you can either run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` or invoke the interpreter directly via `.\.venv\Scripts\python.exe`.

### 3. Install Dependencies

For Phase 0 & Phase 1 (minimal dependencies):

```powershell
python -m pip install pydantic pytest python-dotenv
```

For the full project stack (all phases):

```powershell
python -m pip install -r requirements.txt
```

### 4. Configure Environment Variables (Optional in Mock Mode)

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

In mock mode, `MOCK_MODE=true` is enabled by default so you do **not** need real API keys to run or test the application.

---

## Running Locally (Mock Mode)

Validate configuration only:

```powershell
python -m app.main --validate-config
```

Run the full mock pipeline (discovery → verification → matching → resumes → guides → reports → Resume Evolution → mock Drive/Gmail delivery):

```powershell
python -m app.main --mock
```

Run the test suite:

```powershell
python -m pytest -v
```

Phase 10 end-to-end validation (offline, no live Google/GitHub calls): `python -m pytest -q` reports **228 passed**. A two-run mock pipeline in an isolated output directory generated 3 PDF + 3 DOCX resumes, 3 application guides, an HTML/PDF report, and a Resume Evolution report, with 0 validation failures and 0 errors; the second run skipped all 3 delivered jobs, generated no resumes, and made 0 Gemini calls. CLI checks cover `--validate-config`, `--show-job-history`, `--build-identity`, `--resume-file`, and `--learning-progress-file` (exit codes 0/2/3/4). No test contacts Gmail, Drive, Gemini, Firecrawl, or GitHub. Live discovery uses the Firecrawl v2 SDK/API (`firecrawl>=4.63,<5.0`) with a `/v2` REST fallback; the retired v1 `FirecrawlApp`/`scrape_url` integration has been removed, and HTTP 410 failures are reported without retrying. Live Gemini structured output uses a sanitized Gemini-compatible JSON Schema via `response_json_schema` (both SDK and REST); permanent HTTP 400 schema failures are surfaced as `intelligence_schema_error` without retries, while transient 429/5xx/transport errors use bounded exponential-backoff retries and malformed/empty responses fail loudly instead of producing fake analysis.

Record user-confirmed learning progress for Resume Evolution (a JSON list of `LearningProgress` updates; each item needs `user_confirmed_at`, and `Implemented`/`Demonstrated` also need evidence):

```powershell
python -m app.main --learning-progress-file .\my_progress_updates.json
```

Each mock/live run also writes `generated/Resume-Evolution/Resume_Evolution_<date>_<run_id>.md` and `.json`, and includes a short evolution snapshot in the main internship report. Resume Evolution never edits resumes or profiles.

---

## Persistent History & Delivery (Phase 8)

GitHub Actions runners are ephemeral, so the agent does **not** rely on runner-local
SQLite for cross-run state. Durable history lives in `state/job_history.json` and is
committed through the **GitHub Contents API** using optimistic concurrency (blob SHA
plus merge-on-conflict). This survives independent workflow runs and needs no paid
service. The history contains job fingerprints, statuses, report IDs, and Drive links —
never candidate PII or credentials.

Backend selection (`JOB_HISTORY_BACKEND`):

| Value | Behaviour |
| --- | --- |
| `auto` (default) | GitHub backend when running live with `GITHUB_TOKEN` + `GITHUB_REPOSITORY`; otherwise local JSON. Mock runs use disabled/no-op history so tests stay isolated. |
| `github` | Require a token and repository; fail with a configuration error if missing. |
| `local` | Atomic local JSON at `JOB_HISTORY_PATH` (development/tests only). |
| `disabled` | No durable history (duplicate suppression off). |

A job is skipped only when its report was **successfully delivered** within
`JOB_HISTORY_DEDUPE_DAYS` (default 30). Failed deliveries remain retryable, and
closed/rejected listings are never suppressed, so a genuinely reopened role can be
reported again.

Durable history is bounded safely: `JOB_HISTORY_RETENTION_DAYS` (default 365; `0`
disables pruning) removes only stale, never-reported discovery/rejected records.
Reported/delivered jobs, artifacts, notes, recorded failures, and active application
records are always preserved. Stored error strings are redacted and truncated; the
history keeps structured error categories plus sanitized messages, and the
`--show-job-history` CLI prints counts/categories without raw historical error text.

Inspect the durable history without running the pipeline:

```powershell
python -m app.main --show-job-history
python -m app.main --show-job-history --job-history-file .\state\job_history.json
```

Delivery order and failure isolation:

1. Upload the HTML/PDF report, per-job tailored PDF/DOCX resumes, application guides,
   a PII-free tracker CSV, and Resume Evolution artifacts to the private Drive folder
   tree (`Reports/<Weekday>`, `Tailored-Resumes/<Company_Role>`, `Application-Guides`,
   `Application-Tracker`, `Resume-Evolution`).
2. Email an HTML report with job details, direct apply links, Drive resume links, and
   the PDF report attached.
3. A failed Drive file does not block other files or the email. A failed email does
   not delete local or Drive artifacts. Run status is recorded as `success`, `partial`,
   `failed`, or `skipped`.

In mock mode, in-memory Drive/Gmail clients are used and no network calls are made.
For live Google setup (OAuth scopes, one-time token, GitHub Secrets), see
[`docs/google-workspace-setup.md`](docs/google-workspace-setup.md).

Required/recommended GitHub configuration: `GOOGLE_OAUTH_TOKEN_JSON` and
`GMAIL_RECIPIENT_EMAIL` secrets; `GMAIL_SENDER_EMAIL` variable (required when
delivery is enabled); optional `GOOGLE_DRIVE_ROOT_FOLDER`, `DELIVERY_ENABLED`,
`GMAIL_MAX_RETRIES`, `GOOGLE_DRIVE_MAX_RETRIES`, and
`JOB_HISTORY_RETENTION_DAYS` variables. The OAuth
client-secret JSON is used only as the local input to `scripts/google_oauth_setup.py`
and is not a runtime secret. Drive transient 429/5xx/timeout errors are retried with
capped exponential backoff while re-checking the target by name for idempotency.
`GITHUB_TOKEN` is provided
automatically by Actions for history writes; the Phase 9 workflow grants
`permissions: contents: write` (or set `GITHUB_HISTORY_BRANCH` to an unprotected
branch). In live mode, enabled delivery with missing or unusable credentials is
recorded as `delivery_config_error` with the exact safe reason and the affected
channel is marked failed instead of silently disappearing. The shared Google
credential loader reuses a still-valid access token without refreshing it, refreshes
only when the token is expired or missing, and classifies malformed, revoked,
expired, and unrefreshable credentials without exposing tokens, client secrets,
email addresses, or raw Google provider responses. Idempotent Drive updates and
partial-delivery history keep retries from creating duplicate Drive files or
duplicate report emails.

---

## GitHub Actions Deployment (Phase 9)

The production schedule is defined in
[`.github/workflows/internship-agent.yml`](.github/workflows/internship-agent.yml).

| Property | Configuration |
| --- | --- |
| Schedule | `0 2 * * 1,3,5` — Monday, Wednesday, Friday at 02:00 UTC (07:30 Asia/Kolkata) |
| Manual trigger | `workflow_dispatch` (Actions tab → **Run workflow**) |
| Permissions | `contents: write` only (for `state/job_history.json` commits); no other scopes |
| Concurrency | Fixed group `ai-internship-agent`, `cancel-in-progress: false` — runs are serialized and in-flight delivery/history updates are never cancelled |
| Timeouts | Job 20 min; dependency install and preflight steps 5 min; agent step 15 min |
| Runtime mode | `MOCK_MODE=false`, `APP_ENV=production`, `JOB_HISTORY_BACKEND=github`, `LOG_FORMAT=json` |

Scheduled workflows on GitHub Actions can start several minutes after the cron time
during peak load; the workflow targets 07:30 IST but does not promise exact-minute
execution. The agent never auto-applies, never contacts recruiters, and never upgrades
to a paid service or runs `pip install --upgrade`.

### What the workflow does

1. Checks out the private repository with `persist-credentials: false` and a shallow fetch. Third-party actions are pinned to full commit SHAs (version comments alongside).
2. Sets up Python 3.11 with pip caching and installs the bounded dependencies in `requirements.txt` (`python -m pip install --no-input -r requirements.txt`).
3. Runs `python -m app.deployment.preflight` to verify required secrets, OAuth token shape/scopes and runtime usability (reusing a valid access token without refresh, or refreshing an expired/missing token), required sender and optional retry/retention variables, and GitHub repository/history configuration **without printing any values or raw provider responses**.
4. Runs `python -m app.main --validate-config` to validate application settings and print a redacted summary.
5. Runs `python -m app.main --show-job-history` to prove the GitHub Contents history backend is readable before spending any AI/discovery quota.
6. Runs `python -m app.main` (the existing agent entry point). It captures the exit code, writes it to `AGENT_EXIT_CODE`, and re-exits with that code so failures remain failures.
7. Always writes a sanitized diagnostics artifact (`diagnostics/run_summary.json`) containing only workflow context, exit code, and PII-free history counts/statuses, and adds a short summary to the run's step summary.
8. Always uploads only `diagnostics/` as an artifact (14-day retention). Generated resumes, reports, application guides, email addresses, raw logs, and secrets are **never** uploaded as artifacts.
9. On failure, emits a GitHub error annotation and appends a failure note to the step summary; GitHub sends its native failure notifications according to your GitHub notification settings (for scheduled runs, to the user who last modified the workflow).

### Required GitHub Secrets

Configure these under *Settings → Secrets and variables → Actions → Secrets*:

| Secret | Required | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Yes (live mode) | Job analysis via Gemini free tier |
| `FIRECRAWL_API_KEY` | Yes (live mode) | Internship discovery/verification via Firecrawl free tier |
| `GOOGLE_OAUTH_TOKEN_JSON` | Yes unless `DELIVERY_ENABLED=false` | Refreshable Google OAuth token JSON for private Drive uploads and Gmail delivery |
| `GMAIL_RECIPIENT_EMAIL` | Yes unless `DELIVERY_ENABLED=false` | Destination address for the report email |

No personal access token is required for history: the workflow passes the
auto-generated `GITHUB_TOKEN` (`${{ secrets.GITHUB_TOKEN }}`) and `GITHUB_REPOSITORY`
(`${{ github.repository }}`) to the steps that need them. The token's only granted
permission is `contents: write`. See
[`docs/google-workspace-setup.md`](docs/google-workspace-setup.md) for generating
`GOOGLE_OAUTH_TOKEN_JSON`.

Optional repository **variables** (*Settings → Secrets and variables → Actions →
Variables*):

| Variable | Default | Purpose |
| --- | --- | --- |
| `DELIVERY_ENABLED` | `true` | Set `false` to run without Drive/Gmail delivery |
| `GOOGLE_DRIVE_ROOT_FOLDER` | `Internship-Agent` | Root folder in private Google Drive |
| `GMAIL_SENDER_EMAIL` | blank (required when delivery is enabled) | Sender must be the authenticated Gmail account or a verified send-as alias; required because the least-privilege `gmail.send` scope cannot read the Gmail profile or send-as list |
| `GMAIL_MAX_RETRIES` | `3` | Transient Gmail retry attempts (1–6) |
| `GOOGLE_DRIVE_MAX_RETRIES` | `3` | Transient Drive retry attempts with exponential backoff (1–6) |
| `JOB_HISTORY_RETENTION_DAYS` | `365` | Prune stale never-reported discovery/rejected records; `0` disables pruning |
| `GITHUB_HISTORY_BRANCH` | repository default branch | Branch for history commits if the default branch is protected |
| `JOBS_PER_REPORT` | `4` | Number of tailored roles per run (useful for a low-volume first live run) |

### First manual GitHub Actions run

The workflow and all code paths are validated offline (Phase 10). The first live run remains a deliberate manual step:

1. Create a **private** GitHub repository and push this project to the default branch (for example `main`), including `state/job_history.json`.
2. Add the required repository secrets and any optional variables listed above.
3. Confirm repository workflow permissions allow `contents: write` (*Settings → Actions → General → Workflow permissions*); if branch protection/rulesets block direct commits, allow GitHub Actions or set `GITHUB_HISTORY_BRANCH` to an unprotected branch.
4. Open the repository's **Actions** tab → **Internship Agent (Scheduled Run)** → **Run workflow** → choose the default branch → **Run workflow**.
5. Open the new run and confirm these steps pass in order: *Validate deployment secrets and variables*, *Validate application configuration*, *Verify GitHub job history access*, *Run internship agent*.
6. Inspect the run:
   - **Step logs**: structured JSON logs include a `run_id`; secrets and candidate email addresses are redacted.
   - **Run summary**: the run page shows counts, history backend, quota status, and delivery status without PII.
   - **Artifacts**: download `internship-agent-diagnostics-<run_id>-<attempt>` → `run_summary.json` (sanitized operational diagnostics only).
   - **Drive/Gmail**: verify the report email and private Drive tree. Jobs remain `GENERATED` and retryable until both Drive and Gmail delivery channels succeed; only then are they marked `REPORTED`. Partial delivery preserves successful artifacts, records `delivery_failures`, and retries only the missing channel on the next run.
   - **History**: confirm a `chore: update internship job history [skip ci]` commit updated `state/job_history.json`.
7. A later manual or scheduled run skips recently delivered jobs and does not re-generate their resumes.

### Inspecting failures and logs

- Open **Actions → Internship Agent (Scheduled Run) → failed run**. Each failed step is marked red; the agent step exits with the same non-zero code as `python -m app.main`.
- Preflight failures name the missing/invalid secret or variable but never print its value. Fix the secret in repository settings and re-run.
- Use **Re-run failed jobs** or **Run workflow** for a manual retry; concurrency queues it behind any active run instead of overlapping.
- GitHub sends native workflow failure notifications according to your GitHub notification settings (for scheduled runs, to the user who last modified the workflow). Configure GitHub notifications if you want email alerts; no external notification service is used.
- Never paste OAuth tokens, API keys, or `.env` contents into workflow logs, issues, or chat. If a credential is exposed, revoke it (Google: <https://myaccount.google.com/permissions>; API keys: regenerate in the provider console).

### Deployment troubleshooting

- **`MOCK_MODE must be false`**: the workflow sets this automatically; ensure you did not override it in repository variables or a modified workflow.
- **`--show-job-history` fails or no GitHub history**: confirm the workflow has `permissions: contents: write`, `GITHUB_TOKEN` is passed to the step, the repository is private, and branch protection permits GitHub Actions to commit `state/job_history.json`. If the default branch is protected, set the `GITHUB_HISTORY_BRANCH` variable to an unprotected branch.
- **`history_write_error` / HTTP 403 or 409**: 403 usually means missing Contents write permission or protected branch; 409/422 is a blob-SHA conflict that the backend automatically retries by reloading and merging. Do not disable concurrency.
- **`GOOGLE_OAUTH_TOKEN_JSON` invalid or missing fields/scopes**: regenerate the token locally with `scripts/google_oauth_setup.py`; the preflight checks for a JSON object with `client_id`, `client_secret`, `refresh_token`, and `drive.file` + `gmail.send` scopes.
- **OAuth token stops working after about 7 days**: External OAuth apps in *Testing* status can expire refresh tokens after 7 days; publish the app or re-authorise weekly. See [`docs/google-workspace-setup.md`](docs/google-workspace-setup.md).
- **Delivery `skipped` / `delivery_config_error`**: check `DELIVERY_ENABLED`, `GOOGLE_OAUTH_TOKEN_JSON`, `GMAIL_RECIPIENT_EMAIL`, and `GMAIL_SENDER_EMAIL`. Set `GMAIL_SENDER_EMAIL` to the authenticated Gmail account or a verified Gmail send-as alias; Gmail rejects unauthorised senders with a sanitized configuration error. If total delivery fails, jobs stay `GENERATED` (retryable) and are not silently marked `REPORTED`; local/Drive artifacts are retained where available and the workflow exits non-zero.
- **`intelligence_schema_error` / Gemini HTTP 400 `INVALID_ARGUMENT`**: Gemini rejected the structured-output schema or request. The client sends a sanitized Gemini-compatible JSON Schema via `response_json_schema`; permanent HTTP 400 (including schema) errors are reported without retrying, while transient 408/429/5xx/transport errors retry with bounded backoff. Check the sanitized error detail in run history and logs; API keys are scrubbed from Gemini error messages. Malformed or empty Gemini responses are recorded as `intelligence_response_error` and never replaced with fabricated analysis.
- **Windows local development**: if `pip.exe` is blocked by Windows Application Control, use `python -m pip ...` instead.

---

## Secrets & Security Policy

1. **Never commit `.env`**, `credentials.json`, `token.json`, `google_token.json`, or any API keys/OAuth tokens.
2. **Never commit your master resume** (`*Shiva_Komal_Resume*`, `*master_resume*`) or `SHIVA_PROFESSIONAL_IDENTITY.md` to a public repository.
3. **Never commit `generated/`** PDF/DOCX artifacts, local `.db` SQLite files, or `data/private/`.
4. All structured logs automatically redact common API key / token patterns and avoid printing secret configuration fields.
5. `state/job_history.json` is intended to be tracked, but only in a **private** repository. It stores employer/role/URL/Drive-link history and never candidate contact details.
6. Treat the Google OAuth token JSON as a bearer credential. Revoke it at <https://myaccount.google.com/permissions> if it is exposed.

---

## Cloud Deployment Notes

- **GitHub Actions**: See [GitHub Actions Deployment (Phase 9)](#github-actions-deployment-phase-9) above for schedule, secrets/variables, first manual run, log/artifact inspection, and troubleshooting.
- **Google Workspace**: See [`docs/google-workspace-setup.md`](docs/google-workspace-setup.md). Publish the OAuth app or expect 7-day refresh-token expiry while it remains in Testing.
- **Architecture**: See [`docs/architecture.md`](docs/architecture.md) for the workflow, history, and delivery design.
