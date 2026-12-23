"""Phase 9 tests: GitHub Actions workflow, preflight, history, and diagnostics."""

from __future__ import annotations

import base64
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config.settings import load_settings
from app.database.history import (
    JobHistoryRepository,
    LocalJsonHistoryBackend,
    build_history_repository,
    history_summary,
    upsert_discovered_jobs,
)
from app.database.models import (
    HistoryRunRecord,
    Job,
    JobHistory,
    JobHistoryRecord,
    JobProcessingStatus,
    VerificationStatus,
)
from app.deployment import diagnostics, preflight
from app.main import main as cli_main
from app.storage.google_auth import GoogleCredentialError
from app.utils.logging import redact_text

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "internship-agent.yml"
REQUIREMENTS_PATH = PROJECT_ROOT / "requirements.txt"

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.send"
NOW = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)

SENTINELS = {
    "gemini": "gemini-secret-SENTINEL-1234567890",
    "firecrawl": "firecrawl-secret-SENTINEL-1234567890",
    "google_client": "google-client-secret-SENTINEL-1234567890",
    "google_refresh": "google-refresh-token-SENTINEL-1234567890",
    "github": "github-token-SENTINEL-1234567890",
    "recipient": "recipient-sentinel@example.com",
    "sender": "sender-sentinel@example.com",
}


def _google_token(**overrides: Any) -> str:
    token: dict[str, Any] = {
        "token": "access-token-SENTINEL-1234567890",
        "refresh_token": SENTINELS["google_refresh"],
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "client-id.apps.googleusercontent.com",
        "client_secret": SENTINELS["google_client"],
        "scopes": [DRIVE_SCOPE, GMAIL_SCOPE],
        "type": "authorized_user",
    }
    token.update(overrides)
    return json.dumps(token)


def _live_environment(**overrides: str) -> dict[str, str]:
    env = {
        "APP_ENV": "production",
        "MOCK_MODE": "false",
        "DELIVERY_ENABLED": "true",
        "JOB_HISTORY_BACKEND": "github",
        "GEMINI_API_KEY": SENTINELS["gemini"],
        "FIRECRAWL_API_KEY": SENTINELS["firecrawl"],
        "GOOGLE_OAUTH_TOKEN_JSON": _google_token(),
        "GMAIL_RECIPIENT_EMAIL": SENTINELS["recipient"],
        "GMAIL_SENDER_EMAIL": SENTINELS["sender"],
        "GITHUB_TOKEN": SENTINELS["github"],
        "GITHUB_REPOSITORY": "owner/private-repo",
    }
    env.update(overrides)
    return env


def _offline_credential_loader(raw_token: str, scopes: Any) -> Any:
    assert raw_token
    assert tuple(scopes) == (DRIVE_SCOPE, GMAIL_SCOPE)
    return object()


def _load_workflow() -> tuple[str, dict[str, Any]]:
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    return raw, parsed


def _on_block(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML implements YAML 1.1 where unquoted `on` parses as boolean True.
    block = workflow["on"] if "on" in workflow else workflow[True]
    assert isinstance(block, dict)
    return block


def _job(workflow: dict[str, Any]) -> dict[str, Any]:
    return workflow["jobs"]["run-agent"]


def _steps_by_name(workflow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    steps = _job(workflow)["steps"]
    return {str(step.get("name", "")): step for step in steps}


def _assert_no_sentinels(text: str) -> None:
    for sentinel in SENTINELS.values():
        assert sentinel not in text


# ---------------------------------------------------------------------------
# Workflow structure, schedule, permissions, concurrency, and secret hygiene
# ---------------------------------------------------------------------------


def test_workflow_yaml_is_valid_and_defines_schedule_and_manual_trigger() -> None:
    raw, workflow = _load_workflow()
    assert isinstance(workflow, dict)
    assert workflow["name"]

    on_block = _on_block(workflow)
    schedule = on_block["schedule"]
    assert isinstance(schedule, list) and len(schedule) == 1
    assert schedule[0]["cron"] == "0 2 * * 1,3,5"
    assert "workflow_dispatch" in on_block
    assert "push" not in on_block
    assert "pull_request" not in on_block

    # Only the history-commit permission is granted.
    assert workflow["permissions"] == {"contents": "write"}
    assert "write-all" not in raw

    concurrency = workflow["concurrency"]
    assert concurrency["group"] == "ai-internship-agent"
    assert concurrency["cancel-in-progress"] is False

    job = _job(workflow)
    assert job["runs-on"] == "ubuntu-latest"
    assert isinstance(job["timeout-minutes"], int)
    assert 5 <= job["timeout-minutes"] <= 30
    assert "continue-on-error" not in job

    workflow_env = workflow["env"]
    assert workflow_env["MOCK_MODE"] == "false"
    assert workflow_env["JOB_HISTORY_BACKEND"] == "github"
    assert workflow_env["APP_ENV"] == "production"


def test_workflow_steps_cover_checkout_install_validation_history_and_agent() -> None:
    _raw, workflow = _load_workflow()
    steps = _steps_by_name(workflow)
    ordered = _job(workflow)["steps"]

    checkout = ordered[0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["fetch-depth"] == 1
    assert "env" not in checkout

    setup = steps["Set up Python 3.11"]
    assert setup["uses"].startswith("actions/setup-python@")
    assert setup["with"]["python-version"] == "3.11"
    assert setup["with"]["cache"] == "pip"
    assert "env" not in setup

    install = steps["Install dependencies"]
    install_run = install["run"]
    assert "python -m pip install" in install_run
    assert "-r requirements.txt" in install_run
    assert "--no-input" in install_run
    assert "--upgrade" not in install_run
    assert "pip.exe" not in install_run
    assert "env" not in install

    preflight_step = steps["Validate deployment secrets and variables"]
    assert preflight_step["run"] == "python -m app.deployment.preflight"
    assert preflight_step["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert preflight_step["env"]["GITHUB_REPOSITORY"] == "${{ github.repository }}"

    config_step = steps["Validate application configuration"]
    assert config_step["run"] == "python -m app.main --validate-config"
    assert config_step["env"]["GEMINI_API_KEY"] == "${{ secrets.GEMINI_API_KEY }}"
    assert config_step["env"]["FIRECRAWL_API_KEY"] == "${{ secrets.FIRECRAWL_API_KEY }}"
    # The config step does not need the Google OAuth token or GitHub token.
    assert "GOOGLE_OAUTH_TOKEN_JSON" not in config_step["env"]
    assert "GITHUB_TOKEN" not in config_step["env"]

    history_step = steps["Verify GitHub job history access"]
    assert history_step["run"] == "python -m app.main --show-job-history"
    assert history_step["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"

    agent_step = steps["Run internship agent"]
    assert "python -m app.main" in agent_step["run"]
    assert "AGENT_EXIT_CODE=${agent_exit_code}" in agent_step["run"]
    assert 'exit "${agent_exit_code}"' in agent_step["run"]
    assert agent_step["timeout-minutes"] <= 15
    assert "continue-on-error" not in agent_step
    assert agent_step["env"]["GEMINI_API_KEY"] == "${{ secrets.GEMINI_API_KEY }}"
    assert agent_step["env"]["FIRECRAWL_API_KEY"] == "${{ secrets.FIRECRAWL_API_KEY }}"
    assert (
        agent_step["env"]["GOOGLE_OAUTH_TOKEN_JSON"]
        == "${{ secrets.GOOGLE_OAUTH_TOKEN_JSON }}"
    )
    assert (
        agent_step["env"]["GMAIL_RECIPIENT_EMAIL"]
        == "${{ secrets.GMAIL_RECIPIENT_EMAIL }}"
    )
    assert agent_step["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert agent_step["env"]["DELIVERY_ENABLED"] == "${{ vars.DELIVERY_ENABLED }}"

    diagnostics_step = steps["Write sanitized diagnostics"]
    assert diagnostics_step["if"] == "always()"
    assert diagnostics_step["run"] == "python -m app.deployment.diagnostics"
    assert diagnostics_step["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert "GEMINI_API_KEY" not in diagnostics_step["env"]

    upload_step = steps["Upload sanitized diagnostics"]
    assert upload_step["if"] == "always()"
    assert upload_step["uses"].startswith("actions/upload-artifact@")
    assert upload_step["with"]["path"] == "diagnostics/"
    assert upload_step["with"]["if-no-files-found"] == "ignore"
    assert "generated" not in str(upload_step["with"]["path"])
    assert "github.run_id" in upload_step["with"]["name"]

    failure_step = steps["Record workflow failure summary"]
    assert failure_step["if"] == "failure()"
    assert "GITHUB_STEP_SUMMARY" in failure_step["run"]
    assert "native failure notifications" in failure_step["run"]


def test_workflow_contains_no_hardcoded_secrets_or_pii() -> None:
    raw, workflow = _load_workflow()
    _assert_no_sentinels(raw)
    assert "Shiva" not in raw
    assert "owner@example.com" not in raw
    for pattern in ("AIza", "ghp_", "ya29.", "BEGIN PRIVATE KEY", "refresh_token"):
        assert pattern not in raw

    allowed_secrets = {
        "GEMINI_API_KEY",
        "FIRECRAWL_API_KEY",
        "GOOGLE_OAUTH_TOKEN_JSON",
        "GMAIL_RECIPIENT_EMAIL",
        "GITHUB_TOKEN",
    }
    referenced = set(re.findall(r"secrets\.([A-Z0-9_]+)", raw))
    assert referenced == allowed_secrets

    secret_env_keys = {
        "GEMINI_API_KEY",
        "FIRECRAWL_API_KEY",
        "GOOGLE_OAUTH_TOKEN_JSON",
        "GMAIL_RECIPIENT_EMAIL",
        "GITHUB_TOKEN",
    }
    for step in _job(workflow)["steps"]:
        for key, value in (step.get("env") or {}).items():
            if key in secret_env_keys:
                assert str(value).startswith("${{ secrets.") or str(value).startswith(
                    "${{ github."
                ), f"Non-expression value for secret env {key}"
    # No raw shell references to secret variables inside run scripts.
    for step in _job(workflow)["steps"]:
        script = str(step.get("run", ""))
        for key in secret_env_keys - {"GITHUB_TOKEN"}:
            assert f"${key}" not in script
            assert f"${{{key}}}" not in script


def test_requirements_and_install_command_are_safe_and_pyyaml_available() -> None:
    requirements = REQUIREMENTS_PATH.read_text(encoding="utf-8")
    assert "PyYAML>=6.0,<7.0" in requirements
    assert "firecrawl>=4.63,<5.0" in requirements
    assert "firecrawl-py" not in requirements
    for dependency in (
        "pydantic",
        "python-dotenv",
        "google-genai",
        "firecrawl",
        "python-docx",
        "reportlab",
        "pypdf",
        "google-api-python-client",
        "google-auth",
        "google-auth-oauthlib",
    ):
        assert dependency in requirements

    _raw, workflow = _load_workflow()
    install_run = _steps_by_name(workflow)["Install dependencies"]["run"]
    assert "--disable-pip-version-check" in install_run
    assert yaml.safe_load("- cron: '0 2 * * 1,3,5'") == [{"cron": "0 2 * * 1,3,5"}]


# ---------------------------------------------------------------------------
# Preflight secret handling and validation
# ---------------------------------------------------------------------------


def test_preflight_accepts_valid_live_environment_without_printing_secrets() -> None:
    env = _live_environment()
    report = preflight.run_preflight(env, credential_loader=_offline_credential_loader)
    assert report["status"] == "ok"
    assert report["errors"] == []
    assert report["checks"]["live_mode"] == "ok"
    assert report["checks"]["google_oauth_token"] == "configured"
    assert report["checks"]["gmail_recipient"] == "configured"
    assert report["checks"]["gmail_sender"] == "configured"
    assert report["checks"]["github_repository"] == "ok"

    out, err = io.StringIO(), io.StringIO()
    assert preflight.main(
        env,
        out=out,
        err=err,
        credential_loader=_offline_credential_loader,
    ) == 0
    rendered = out.getvalue() + err.getvalue()
    assert json.loads(out.getvalue())["status"] == "ok"
    _assert_no_sentinels(rendered)


def test_preflight_allows_disabled_delivery_without_google_credentials() -> None:
    env = _live_environment(
        DELIVERY_ENABLED="false",
        GOOGLE_OAUTH_TOKEN_JSON="",
        GMAIL_RECIPIENT_EMAIL="",
        GMAIL_SENDER_EMAIL="",
    )
    report = preflight.run_preflight(env)
    assert report["status"] == "ok"
    assert report["checks"]["delivery_enabled"] == "false"
    assert report["checks"]["google_oauth_token"] == "delivery_disabled"
    assert report["checks"]["gmail_recipient"] == "delivery_disabled"
    assert report["checks"]["gmail_sender"] == "delivery_disabled"


def test_preflight_requires_gmail_sender_when_delivery_enabled() -> None:
    env = _live_environment()
    env.pop("GMAIL_SENDER_EMAIL")
    report = preflight.run_preflight(env)
    assert report["status"] == "preflight_error"
    assert report["checks"]["gmail_sender"] == "missing"
    assert any(
        "GMAIL_SENDER_EMAIL is not configured" in message
        and "gmail.send-only" in message
        for message in report["errors"]
    )
    rendered = json.dumps(report)
    assert "derived" not in rendered.lower()
    _assert_no_sentinels(rendered)


@pytest.mark.parametrize(
    ("overrides", "expected_error_fragment"),
    [
        ({"MOCK_MODE": ""}, "MOCK_MODE must be false"),
        ({"MOCK_MODE": "true"}, "MOCK_MODE must be false"),
        ({"GEMINI_API_KEY": ""}, "GEMINI_API_KEY"),
        ({"FIRECRAWL_API_KEY": ""}, "FIRECRAWL_API_KEY"),
        ({"GOOGLE_OAUTH_TOKEN_JSON": ""}, "GOOGLE_OAUTH_TOKEN_JSON"),
        (
            {"GOOGLE_OAUTH_TOKEN_JSON": "not-json-SENTINEL-1234567890"},
            "not valid JSON",
        ),
        (
            {"GOOGLE_OAUTH_TOKEN_JSON": json.dumps({"client_id": "cid-SENTINEL-1234567890"})},
            "missing required authorised-user fields",
        ),
        (
            {"GOOGLE_OAUTH_TOKEN_JSON": _google_token(scopes=[DRIVE_SCOPE])},
            "missing required OAuth scopes",
        ),
        ({"GMAIL_RECIPIENT_EMAIL": ""}, "GMAIL_RECIPIENT_EMAIL"),
        (
            {"GMAIL_RECIPIENT_EMAIL": "not-an-email-SENTINEL-1234567890"},
            "does not look like a valid email address",
        ),
        ({"GMAIL_SENDER_EMAIL": ""}, "GMAIL_SENDER_EMAIL is not configured"),
        (
            {"GMAIL_SENDER_EMAIL": "not-an-email-SENTINEL-1234567890"},
            "GMAIL_SENDER_EMAIL does not look like a valid email address",
        ),
        ({"GITHUB_TOKEN": ""}, "GITHUB_TOKEN"),
        ({"GITHUB_REPOSITORY": ""}, "GITHUB_REPOSITORY"),
        ({"GITHUB_REPOSITORY": "not-a-repo"}, "owner/repo"),
        ({"JOB_HISTORY_BACKEND": "local"}, "JOB_HISTORY_BACKEND"),
        ({"DELIVERY_ENABLED": "sometimes"}, "DELIVERY_ENABLED"),
    ],
)
def test_preflight_rejects_invalid_configuration_without_leaking_values(
    overrides: dict[str, str], expected_error_fragment: str
) -> None:
    env = _live_environment(**overrides)
    out, err = io.StringIO(), io.StringIO()
    assert (
        preflight.main(
            env,
            out=out,
            err=err,
            credential_loader=_offline_credential_loader,
        )
        == 2
    )

    report = json.loads(err.getvalue())
    assert report["status"] == "preflight_error"
    assert any(expected_error_fragment in message for message in report["errors"])
    rendered = out.getvalue() + err.getvalue()
    _assert_no_sentinels(rendered)
    assert "not-json-SENTINEL" not in rendered
    assert "not-an-email-SENTINEL" not in rendered
    assert "cid-SENTINEL" not in rendered


def test_preflight_rejects_unusable_google_credentials_without_leaking_secrets() -> None:
    env = _live_environment()
    calls: list[tuple[str, tuple[str, ...]]] = []

    def _failing_loader(raw_token: str, scopes: Any) -> Any:
        calls.append((raw_token, tuple(scopes)))
        raise GoogleCredentialError(
            "Google OAuth token refresh failed: the refresh token is expired, "
            "revoked, or invalid (invalid_grant); re-authorise locally and verify "
            "connectivity.",
            reason="refresh_token_expired_or_revoked",
        )

    out, err = io.StringIO(), io.StringIO()
    assert (
        preflight.main(
            env,
            out=out,
            err=err,
            credential_loader=_failing_loader,
        )
        == 2
    )
    report = json.loads(err.getvalue())
    assert report["status"] == "preflight_error"
    assert report["checks"]["google_oauth_token"] == "unusable"
    assert any(
        "refresh failed" in message and "expired, revoked, or invalid" in message
        for message in report["errors"]
    )
    assert calls == [(env["GOOGLE_OAUTH_TOKEN_JSON"], (DRIVE_SCOPE, GMAIL_SCOPE))]
    rendered = out.getvalue() + err.getvalue()
    _assert_no_sentinels(rendered)
    assert "raw-provider-response-SENTINEL" not in rendered


def test_preflight_skips_runtime_credential_check_when_other_delivery_config_invalid() -> None:
    env = _live_environment(GMAIL_SENDER_EMAIL="")
    calls: list[Any] = []

    def _loader(raw_token: str, scopes: Any) -> Any:
        calls.append((raw_token, scopes))
        return object()

    report = preflight.run_preflight(env, credential_loader=_loader)
    assert report["status"] == "preflight_error"
    assert report["checks"]["gmail_sender"] == "missing"
    assert calls == []


def test_workflow_injects_delivery_contract_into_preflight_and_agent() -> None:
    _raw, workflow = _load_workflow()
    steps = _steps_by_name(workflow)
    preflight_env = steps["Validate deployment secrets and variables"]["env"]
    agent_env = steps["Run internship agent"]["env"]
    expected = {
        "DELIVERY_ENABLED": "${{ vars.DELIVERY_ENABLED }}",
        "GOOGLE_OAUTH_TOKEN_JSON": "${{ secrets.GOOGLE_OAUTH_TOKEN_JSON }}",
        "GMAIL_RECIPIENT_EMAIL": "${{ secrets.GMAIL_RECIPIENT_EMAIL }}",
        "GMAIL_SENDER_EMAIL": "${{ vars.GMAIL_SENDER_EMAIL }}",
    }
    for key, value in expected.items():
        assert preflight_env[key] == value
        assert agent_env[key] == value


def test_live_config_validation_cli_masks_secrets_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _live_environment(
        DELIVERY_ENABLED="false",
        GITHUB_HISTORY_BRANCH="",
        GOOGLE_DRIVE_ROOT_FOLDER="Internship-Agent",
        GMAIL_MAX_RETRIES="3",
    )
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # Make sure no ambient Google token bypasses the controlled environment.
    monkeypatch.setenv("GOOGLE_OAUTH_TOKEN_JSON", env["GOOGLE_OAUTH_TOKEN_JSON"])

    exit_code = cli_main(
        ["--validate-config", "--env-file", str(tmp_path / "missing.env")]
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ok"
    assert payload["config"]["mock_mode"] is False
    assert payload["config"]["app_env"] == "production"
    assert payload["config"]["gemini_api_key"] == "***configured***"
    assert payload["config"]["firecrawl_api_key"] == "***configured***"
    _assert_no_sentinels(captured.out + captured.err)


# ---------------------------------------------------------------------------
# Durable GitHub history backend under Actions-like configuration
# ---------------------------------------------------------------------------


class _FakeGitHubContentsAPI:
    def __init__(self) -> None:
        self.content: bytes | None = None
        self.sha = ""
        self.methods: list[str] = []
        self.auth_headers: list[str] = []

    def __call__(
        self,
        url: str,
        method: str,
        headers: dict[str, str],
        data: bytes | None,
    ) -> tuple[int, dict[str, str], bytes]:
        self.methods.append(method)
        self.auth_headers.append(headers.get("Authorization", ""))
        assert url == (
            "https://api.github.com/repos/owner/private-repo/contents/"
            "state/job_history.json"
        )
        if method == "GET":
            if self.content is None:
                return 404, {}, b'{"message": "Not Found"}'
            payload = {
                "content": base64.b64encode(self.content).decode("ascii"),
                "sha": self.sha,
            }
            return 200, {}, json.dumps(payload).encode("utf-8")
        assert method == "PUT" and data is not None
        payload = json.loads(data.decode("utf-8"))
        if self.sha and payload.get("sha") != self.sha:
            return 409, {}, b'{"message": "sha does not match"}'
        self.content = base64.b64decode(payload["content"])
        self.sha = f"sha-{len(self.methods)}-{len(self.content)}"
        return 200, {}, json.dumps({"content": {"sha": self.sha}}).encode("utf-8")


def test_workflow_environment_selects_github_history_backend_with_write_permission(
    tmp_path: Path,
) -> None:
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ=_live_environment(),
    )
    repository = build_history_repository(settings)
    assert repository.enabled is True
    assert repository.describe() == (
        "github:owner/private-repo:state/job_history.json@default-branch"
    )

    api = _FakeGitHubContentsAPI()
    backend = repository.backend
    backend._request = api  # noqa: SLF001 - inject offline fake transport for test

    job = Job(
        job_id="job_fp1",
        fingerprint="fp1",
        company="Example Corp",
        title="Java Backend Intern",
        location="Hyderabad",
        work_mode="Hybrid",
        description="Java, Spring Boot",
        source_url="https://jobs.example.com/fp1",
        employer_url="https://careers.example.com/fp1",
        apply_url="https://careers.example.com/fp1/apply",
        canonical_url="https://jobs.example.com/fp1",
        discovered_at=NOW,
    )
    repository.update(
        lambda history: upsert_discovered_jobs(history, [job], "run_ci", now=NOW)
    )
    assert "GET" in api.methods and "PUT" in api.methods
    assert all(
        header == f"Bearer {SENTINELS['github']}" for header in api.auth_headers
    )

    # A fresh repository instance reads back the committed history (durability).
    reloaded = JobHistoryRepository(backend).load()
    assert [record.fingerprint for record in reloaded.records] == ["fp1"]
    assert api.content is not None
    assert b"SENTINEL" not in api.content

    # The workflow grants exactly the permission the Contents API needs.
    _raw, workflow = _load_workflow()
    assert workflow["permissions"] == {"contents": "write"}


# ---------------------------------------------------------------------------
# Sanitized diagnostics artifact
# ---------------------------------------------------------------------------


def test_diagnostics_payload_excludes_pii_and_redacts_secrets(tmp_path: Path) -> None:
    history = JobHistory(
        records=[
            JobHistoryRecord(
                fingerprint="fp1",
                company="Secret Company Name",
                title="Secret Role Title",
                verification_status=VerificationStatus.VERIFIED_OPEN,
                processing_status=JobProcessingStatus.REPORTED,
                last_reported_at=NOW,
                updated_at=NOW,
            )
        ],
        runs=[
            HistoryRunRecord(
                run_id="run_previous",
                started_at=NOW,
                completed_at=NOW,
                recommended_count=1,
                reported_count=1,
                delivery_status="success",
                errors=[
                    f"safe note containing {SENTINELS['gemini']} and Shiva Komal"
                ],
            )
        ],
        updated_at=NOW,
    )

    def provider(_env: dict[str, str], secrets: tuple[str, ...]):
        summary = history_summary(history)
        # Simulate a backend error that accidentally includes a secret.
        return (
            {
                "enabled": True,
                "backend": f"github:owner/private-repo:state/job_history.json ({SENTINELS['github']})",
                "history": summary,
            },
            f"history read warning {SENTINELS['google_refresh']}",
        )

    env = _live_environment(
        AGENT_EXIT_CODE="1",
        GITHUB_WORKFLOW="Internship Agent (Scheduled Run)",
        GITHUB_RUN_ID="123456",
        GITHUB_RUN_NUMBER="7",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF_NAME="main",
        GITHUB_SHA="abcdef1234567890",
    )
    payload = diagnostics.build_diagnostics_payload(env, history_provider=provider)
    rendered = json.dumps(payload)
    _assert_no_sentinels(rendered)
    assert SENTINELS["recipient"] not in rendered
    assert "Secret Company Name" not in rendered
    assert "Secret Role Title" not in rendered
    assert "Shiva" not in rendered
    assert payload["agent_exit_code"] == 1
    assert payload["history"]["history"]["record_count"] == 1
    assert payload["history"]["history"]["last_run"]["delivery_status"] == "success"
    assert payload["history"]["history"]["last_run"]["error_count"] == 1
    assert "errors" not in payload["history"]["history"]["last_run"]

    summary_path = tmp_path / "step_summary.md"
    output_path = diagnostics.write_diagnostics(
        payload, tmp_path / "diagnostics", step_summary_path=summary_path
    )
    assert output_path == tmp_path / "diagnostics" / "run_summary.json"
    artifact_text = output_path.read_text(encoding="utf-8")
    step_summary = summary_path.read_text(encoding="utf-8")
    _assert_no_sentinels(artifact_text + step_summary)
    assert "Secret Company Name" not in artifact_text + step_summary
    assert "Agent exit code: `1`" in step_summary
    assert "History records: `1`" in step_summary


def test_diagnostics_cli_writes_sanitized_summary_without_network(tmp_path: Path) -> None:
    local_history_path = tmp_path / "history.json"
    repo = JobHistoryRepository(LocalJsonHistoryBackend(local_history_path))
    job = Job(
        job_id="job_fp1",
        fingerprint="fp1",
        company="Example Corp",
        title="Java Backend Intern",
        location="Hyderabad",
        work_mode="Hybrid",
        description="Java",
        source_url="https://jobs.example.com/fp1",
        employer_url="https://careers.example.com/fp1",
        apply_url="https://careers.example.com/fp1/apply",
        canonical_url="https://jobs.example.com/fp1",
        discovered_at=NOW,
    )
    repo.update(
        lambda history: upsert_discovered_jobs(history, [job], "run_ci", now=NOW)
    )

    env = _live_environment(
        JOB_HISTORY_BACKEND="local",
        JOB_HISTORY_PATH=str(local_history_path),
        AGENT_EXIT_CODE="0",
        GITHUB_EVENT_NAME="schedule",
        GITHUB_RUN_ID="999",
    )
    step_summary = tmp_path / "step_summary.md"
    env["GITHUB_STEP_SUMMARY"] = str(step_summary)
    out, err = io.StringIO(), io.StringIO()
    exit_code = diagnostics.main(
        ["--output-dir", str(tmp_path / "diagnostics")],
        environ=env,
        out=out,
        err=err,
    )
    assert exit_code == 0
    assert json.loads(out.getvalue())["status"] == "ok"
    artifact = tmp_path / "diagnostics" / "run_summary.json"
    assert artifact.is_file()
    text = artifact.read_text(encoding="utf-8")
    assert "Example Corp" not in text
    _assert_no_sentinels(text + step_summary.read_text(encoding="utf-8"))
    payload = json.loads(text)
    assert payload["agent_exit_code"] == 0
    assert payload["workflow"]["github_event_name"] == "schedule"
    assert payload["history"]["enabled"] is True
    assert payload["history"]["history"]["record_count"] == 1


def test_cli_run_output_redacts_configured_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Force a mock run while a secret-like value is configured; final stdout must not leak it.
    env = {
        "MOCK_MODE": "true",
        "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
        "GEMINI_API_KEY": SENTINELS["gemini"],
        "GMAIL_RECIPIENT_EMAIL": SENTINELS["recipient"],
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    exit_code = cli_main(["--mock", "--env-file", str(tmp_path / "missing.env")])
    captured = capsys.readouterr()
    assert exit_code == 0
    _assert_no_sentinels(captured.out + captured.err)
    assert "run_id" in captured.out


def test_redact_text_removes_workflow_secret_shapes() -> None:
    sample = (
        f"Bearer {SENTINELS['github']} AIzaSyA1234567890123456789012 "
        f"ya29.abcdefghijklmnop ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    )
    redacted = redact_text(sample)
    _assert_no_sentinels(redacted)
    assert "AIzaSy" not in redacted
    assert "ya29." not in redacted
    assert "ghp_" not in redacted
