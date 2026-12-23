# Google Drive & Gmail Setup (Phase 8) and GitHub Actions Deployment (Phase 9)

The agent uploads reports, tailored resumes, application guides, the application
tracker, and Resume Evolution artifacts to a **private** Google Drive folder, then
emails an HTML report containing job details, apply links, and Drive links for the
generated resumes.

Delivery is optional. If credentials are absent or `DELIVERY_ENABLED=false`, the
pipeline still generates local artifacts and records `skipped` delivery status.

In the scheduled GitHub Actions workflow (`.github/workflows/internship-agent.yml`),
delivery uses the repository secrets `GOOGLE_OAUTH_TOKEN_JSON` and
`GMAIL_RECIPIENT_EMAIL` together with the live-run secrets `GEMINI_API_KEY` and
`FIRECRAWL_API_KEY`. Durable job history uses the automatically provided
`GITHUB_TOKEN`; no personal access token is needed.

---

## 1. Why a one-time OAuth token?

The agent acts on **your own** Drive and Gmail account, so it uses an installed-app
OAuth client and a refreshable user token. A service account cannot send mail as
your Gmail address without domain-wide delegation.

The token is stored only as a GitHub Actions secret (`GOOGLE_OAUTH_TOKEN_JSON`).
No credential is written into the repository or generated artifacts.

Minimum scopes requested:

| Scope | Purpose |
| --- | --- |
| `https://www.googleapis.com/auth/drive.file` | Create/update only files and folders created by this app |
| `https://www.googleapis.com/auth/gmail.send` | Send the report email as the authenticated user |

> **Sender configuration with least-privilege OAuth:** `gmail.send` permits only
> `users.messages.send`; it does **not** permit `users.getProfile` or
> `users.settings.sendAs.list`. Therefore `GMAIL_SENDER_EMAIL` must be configured
> explicitly when delivery is enabled, using either the authenticated Gmail address
> or a verified Gmail send-as alias. The agent sets that address in the MIME `From`
> header and does not call the profile or send-as APIs. Gmail enforces sender
> authorization at send time; an unverified or unauthorised `From` address is
> rejected by Gmail and surfaces as a sanitized, non-retryable configuration error.

---

## 2. Create a Google Cloud project and OAuth client

1. Open <https://console.cloud.google.com/> and create (or select) a project.
2. Enable **Google Drive API** and **Gmail API** under *APIs & Services → Library*.
3. Configure the OAuth consent screen:
   - User type: **External** (personal Gmail) or **Internal** (Google Workspace).
   - Add your Gmail address as a test user while the app is in testing.
   - Scopes: add `drive.file` and `gmail.send`.
4. Go to *APIs & Services → Credentials → Create credentials → OAuth client ID*.
   - Application type: **Desktop app**.
   - Download the client JSON (for example `client_secret_....json`).

> **Refresh-token lifetime caveat:** while an External app is in **Testing** status,
> Google may expire refresh tokens after 7 days. For unattended scheduled runs,
> either publish the app (Google may require verification for the sensitive
> `gmail.send` scope) or re-authorise weekly. Internal Workspace apps are not
> subject to the 7-day testing limit.

---

## 3. Generate the token locally (one time)

Install dependencies first:

```powershell
python -m pip install -r requirements.txt
```

Run the helper **on your own machine, never in CI**:

```powershell
python scripts\google_oauth_setup.py `
  --client-secrets "$env:USERPROFILE\Downloads\client_secret_XXXX.json" `
  --out "$env:USERPROFILE\google_token.json"
```

A browser window opens. Sign in with the Gmail account that should send and receive
the reports, review the scopes, and approve. The helper writes the refreshable token
JSON outside the repository.

The script prints only the output path, never the token contents.

---

## 4. Configure GitHub Actions secrets

In the private GitHub repository: *Settings → Secrets and variables → Actions*.

**Required secrets** for the live scheduled workflow:

| Secret | Required | Value |
| --- | --- | --- |
| `GEMINI_API_KEY` | Yes (live mode) | Gemini API key for job analysis (free tier) |
| `FIRECRAWL_API_KEY` | Yes (live mode) | Firecrawl API key for discovery/verification (free tier) |
| `GOOGLE_OAUTH_TOKEN_JSON` | Yes unless `DELIVERY_ENABLED=false` | Entire token JSON on one line |
| `GMAIL_RECIPIENT_EMAIL` | Yes unless `DELIVERY_ENABLED=false` | Destination address (may be the same Gmail account) |

**Automatic GitHub credentials**: the workflow passes `GITHUB_TOKEN`
(`${{ secrets.GITHUB_TOKEN }}`) and `GITHUB_REPOSITORY` (`${{ github.repository }}`)
to the steps that need them, with workflow permission `contents: write` only. Do not
create a personal access token for history commits. The private-repo setting is
required so `state/job_history.json` and Drive links stay private.

**Optional repository variables** (*Settings → Secrets and variables → Actions →
Variables*):

| Variable | Default | Purpose |
| --- | --- | --- |
| `DELIVERY_ENABLED` | `true` | Set `false` to run without Drive/Gmail delivery (Google secrets then optional) |
| `GOOGLE_DRIVE_ROOT_FOLDER` | `Internship-Agent` | Root folder name in private Drive |
| `GMAIL_SENDER_EMAIL` | blank (required when delivery is enabled) | Sender; must be the authenticated Gmail account or a verified send-as alias. Required because the least-privilege `gmail.send` token cannot read the Gmail profile or send-as list |
| `GMAIL_MAX_RETRIES` | `3` | Transient Gmail retry attempts (1–6) |
| `GOOGLE_DRIVE_MAX_RETRIES` | `3` | Transient Drive retry attempts with exponential backoff (1–6) |
| `JOB_HISTORY_RETENTION_DAYS` | `365` | Prune stale never-reported discovery/rejected records; reported jobs and artifacts are preserved; `0` disables pruning |
| `GITHUB_HISTORY_BRANCH` | default branch | Alternative unprotected branch for history commits if default is protected |
| `JOBS_PER_REPORT` | `4` | Number of tailored roles per run (set `1` for a low-volume first live run) |

Copy the token to the clipboard without printing it, minified to one line:

```powershell
Get-Content "$env:USERPROFILE\google_token.json" -Raw |
  ConvertFrom-Json | ConvertTo-Json -Compress | Set-Clipboard
```

Paste the clipboard contents as the `GOOGLE_OAUTH_TOKEN_JSON` secret value.

The downloaded OAuth client-secret JSON is used only as the local input to
`scripts/google_oauth_setup.py --client-secrets`. The runtime never reads a client
secrets environment variable or secret; scheduled runs need only
`GOOGLE_OAUTH_TOKEN_JSON`.

> If the token is pasted into a shell, workflow log, or issue by mistake, revoke it at
> <https://myaccount.google.com/permissions> and generate a new one. Never paste
> credentials into chat.

---

## 5. What gets created in Drive

All folders are private to the authenticated account:

```text
Internship-Agent/
├── Reports/<Weekday>/              # HTML + PDF internship reports
├── Tailored-Resumes/<Company_Role>/
│   ├── ..._Resume.pdf
│   └── ..._Resume.docx
├── Application-Guides/             # Per-job manual application guides (Markdown)
├── Application-Tracker/            # Application_Tracker.csv snapshot
├── Resume-Evolution/               # Markdown + JSON evolution reports
├── Master-Resume/                  # Reserved for private master-resume artifacts
└── Professional-Identity/          # Reserved for the private identity document
```

Uploads are idempotent by file name and folder: re-running the same report updates
the existing file instead of creating duplicates. Common Drive transient failures
(HTTP 429/5xx and timeouts) are retried with capped exponential backoff; retries
re-check the folder/file by name so a retry cannot create duplicate files or folders.
Permanent errors fail fast without retrying. Each artifact is uploaded independently;
one failure is recorded but does not block the email or other files. After a partial
delivery retry, jobs whose report email was already sent are not emailed again.

The CSV tracker contains employer/role/URLs only — no candidate contact details.

---

## 6. Email contents and failure behaviour

The email contains:

- The run date, counts, and partial/no-match notice.
- Each qualified job with fit score, location, deadline, and direct apply link.
- Drive links for the tailored PDF/DOCX resumes.
- A link to the private Drive folder and uploaded report files.
- The PDF report as an attachment.

If Gmail fails:

- Local report and resume artifacts remain in `generated/`.
- Successfully uploaded Drive files remain available.
- The failure is written to the run record and durable job history.
- The workflow exits non-zero so the failure is visible.
- If Gmail rejects the configured `From` address (not the authenticated account or
  a verified send-as alias), the client returns a sanitized configuration error
  without retrying or exposing the address or token in logs.

If Drive fails but Gmail succeeds, the email still sends (using local artifact
references where Drive links are unavailable) and the run is reported as `partial`.

---

## 7. Verify locally before enabling in CI

```powershell
python -m app.main --validate-config
python -m app.main --show-job-history
```

With real credentials in a local `.env` and `MOCK_MODE=false`, a manual run performs
one live discovery/analysis cycle and delivery. Start with `JOBS_PER_REPORT=1` and
`DELIVERY_ENABLED=true` to verify the connection cheaply.

To disable delivery temporarily:

```text
DELIVERY_ENABLED=false
```

---

## 8. GitHub Actions deployment (Phase 9)

The workflow lives at `.github/workflows/internship-agent.yml`.

- **Schedule**: `0 2 * * 1,3,5` — Monday, Wednesday, Friday at 02:00 UTC
  (07:30 Asia/Kolkata). GitHub may start scheduled runs a few minutes late; do not
  rely on exact-minute execution.
- **Manual trigger**: *Actions → Internship Agent (Scheduled Run) → Run workflow*,
  then choose the default branch and confirm.
- **Concurrency**: all manual and scheduled runs share one concurrency group
  (`ai-internship-agent`) with `cancel-in-progress: false`; a new run queues behind
  an active one instead of overlapping.
- **Permissions**: `contents: write` only, used to commit `state/job_history.json`
  through the GitHub Contents API. The workflow forces `JOB_HISTORY_BACKEND=github`
  so history never silently falls back to ephemeral runner-local JSON.
- **Preflight**: `python -m app.deployment.preflight` checks that required secrets
  exist, that `GOOGLE_OAUTH_TOKEN_JSON` is a JSON object with `client_id`,
  `client_secret`, `refresh_token`, and the `drive.file` + `gmail.send` scopes, and
  that `GITHUB_TOKEN`/`GITHUB_REPOSITORY`/history configuration are present. It then
  constructs credentials through the same loader used by delivery: a still-valid
  access token is reused without a refresh request, while an expired or missing
  access token is refreshed once. Expired, revoked, malformed, or unrefreshable
  credentials fail preflight with a fixed, value-free classification (for example
  `invalid_grant`, `invalid_client`, or network unavailable) before AI/discovery
  quota is spent. It prints only check statuses and safe error text, never secret
  values or raw provider responses.
- **Before spending quota**: `--validate-config` validates settings and
  `--show-job-history` proves GitHub history read access. Then `python -m app.main`
  runs with `MOCK_MODE=false` and `APP_ENV=production`.
- **Diagnostics**: on every run (including failures), the workflow writes and uploads
  only `diagnostics/run_summary.json` (14-day retention) containing workflow context,
  agent exit code, and PII-free history counts/statuses with secrets and recipient
  email redacted. Generated resumes, reports, local logs, and secrets are never
  uploaded as artifacts. Failures also add a GitHub error annotation and step-summary
  note, and GitHub's native failure notifications follow your GitHub notification
  settings (for scheduled runs, to the user who last modified the workflow).

### First manual run checklist

1. Create/push this project to a **private** GitHub repository on its default branch,
   including `state/job_history.json`.
2. Add the four required secrets and the `GMAIL_SENDER_EMAIL` variable (plus any other optional variables) from Section 4.
3. Confirm *Settings → Actions → General → Workflow permissions* permits
   `contents: write`; if branch protection/rulesets block direct commits, allow
   GitHub Actions or set `GITHUB_HISTORY_BRANCH` to an unprotected branch.
4. Trigger the workflow manually and watch these steps pass in order: *Validate
   deployment secrets and variables*, *Validate application configuration*, *Verify
   GitHub job history access*, *Run internship agent*.
5. Open the run summary and download the `internship-agent-diagnostics-<run_id>-<attempt>`
   artifact to inspect `run_summary.json`. Inspect step logs by `run_id`.
6. Confirm the report email arrived, the private Drive tree was populated, and
   `state/job_history.json` received an updated commit. A later run skips recently
   delivered jobs.

### Phase 9 troubleshooting

- **Missing secret or preflight failure**: the report names the secret/variable
  (`GEMINI_API_KEY`, `FIRECRAWL_API_KEY`, `GOOGLE_OAUTH_TOKEN_JSON`,
  `GMAIL_RECIPIENT_EMAIL`, `GMAIL_SENDER_EMAIL`, `GITHUB_TOKEN`, `GITHUB_REPOSITORY`)
  without printing its value. Add/correct it in repository settings and re-run.
- **Gmail rejects the configured sender**: set `GMAIL_SENDER_EMAIL` to the authenticated
  Gmail account or an alias already verified under Gmail *Settings → Accounts → Send mail
  as*. Do not add broader Gmail scopes; the client relies on Gmail's send-time check.
- **OAuth token expired/revoked or 401/invalid_grant**: regenerate locally with
  `scripts/google_oauth_setup.py` and replace the secret. External OAuth apps in
  *Testing* may expire refresh tokens after 7 days; publish the app or re-authorise
  weekly. Preflight now validates token usability, and live delivery surfaces the
  exact safe reason per channel as `delivery_config_error` instead of reporting a
  generic "not configured" error or silently skipping the channel.
- **Preflight says token is missing fields/scopes**: use a fresh token from the helper;
  the preflight expects authorised-user fields and both `drive.file` and `gmail.send`.
  If you intentionally run without delivery, set the `DELIVERY_ENABLED` variable to
  `false` instead of storing an incomplete token.
- **Delivery skipped / `delivery_config_error`**: verify `DELIVERY_ENABLED` is not
  `false`, both delivery secrets are set, and the OAuth token still works. A configured
  channel with invalid or unusable credentials is marked `failed` (not `skipped`) and
  reports the exact safe configuration reason. Total delivery failure leaves jobs
  `GENERATED` (retryable) and fails the workflow; partial delivery records
  `delivery_failures`, retains artifacts, and also exits non-zero. The preflight
  prevents a healthy-looking run from silently skipping delivery when secrets are
  missing or credentials cannot be used.
- **`--show-job-history` fails / `history_write_error` with HTTP 403**: ensure the
  workflow grants `contents: write`, the repository is private, and branch protection
  allows GitHub Actions to commit `state/job_history.json` (or use
  `GITHUB_HISTORY_BRANCH`). HTTP 409/422 is a SHA conflict; the backend reloads,
  merges, and retries automatically. Keep concurrency enabled.
- **History commit did not trigger another workflow run**: expected — commits made with
  `GITHUB_TOKEN` do not trigger new workflow runs, and the commit message includes
  `[skip ci]`.
- **Workflow appears queued**: another scheduled/manual run is active in the
  `ai-internship-agent` concurrency group; it will start after the active run finishes.
