"""Write a sanitized, PII-free diagnostics artifact for GitHub Actions (Phase 9).

The scheduled workflow never uploads generated resumes, reports, master-profile
files, or raw logs as artifacts.  This module writes only operational metadata:
workflow context, agent exit code, durable-history counts/status, and redacted
error messages.  Secrets and email addresses are scrubbed as a final safeguard.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, TextIO

from app.config.settings import load_settings
from app.database.history import build_history_repository, history_summary
from app.utils.logging import redact_pii_text

_CONTEXT_KEYS = (
    "GITHUB_WORKFLOW",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_NUMBER",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_EVENT_NAME",
    "GITHUB_REF_NAME",
    "GITHUB_SHA",
)

_REDACTION_ENV_KEYS = (
    "GEMINI_API_KEY",
    "FIRECRAWL_API_KEY",
    "GOOGLE_OAUTH_TOKEN_JSON",
    "GMAIL_RECIPIENT_EMAIL",
    "GMAIL_SENDER_EMAIL",
    "GITHUB_TOKEN",
    "GH_TOKEN",
)

HistoryProvider = Callable[
    [Mapping[str, str], tuple[str, ...]], tuple[dict[str, Any] | None, str]
]


_NESTED_SECRET_KEYS = {
    "client_secret",
    "refresh_token",
    "access_token",
    "token",
    "id_token",
    "private_key",
}


def _extract_nested_secret_values(raw: str) -> list[str]:
    """Extract sensitive values from JSON credentials (e.g. OAuth token JSON)."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    found: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and key in _NESTED_SECRET_KEYS:
                    text = value.strip()
                    if len(text) >= 4 and text not in found:
                        found.append(text)
                else:
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(data)
    return found


def _redaction_values(environ: Mapping[str, str]) -> tuple[str, ...]:
    values: list[str] = []
    for key in _REDACTION_ENV_KEYS:
        raw = str(environ.get(key, "") or "").strip()
        if len(raw) >= 4 and raw not in values:
            values.append(raw)
        for nested in _extract_nested_secret_values(raw):
            if nested not in values:
                values.append(nested)
    candidate_name = str(environ.get("CANDIDATE_NAME", "") or "").strip()
    if not candidate_name:
        candidate_name = "Shiva Komal"
    for term in (candidate_name, *candidate_name.split()):
        cleaned = term.strip()
        if len(cleaned) >= 2 and cleaned not in values:
            values.append(cleaned)
    return tuple(values)


def _sanitize(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_pii_text(value, secrets)
    if isinstance(value, dict):
        return {key: _sanitize(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize(item, secrets) for item in value]
    return value


def _parse_exit_code(environ: Mapping[str, str]) -> int | None:
    raw = str(environ.get("AGENT_EXIT_CODE", "") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_mock_mode(environ: Mapping[str, str]) -> bool | None:
    raw = str(environ.get("MOCK_MODE", "") or "").strip().lower()
    if not raw:
        return None
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def collect_history_diagnostics(
    environ: Mapping[str, str], secrets: tuple[str, ...]
) -> tuple[dict[str, Any] | None, str]:
    """Load a compact PII-free history summary through the configured backend."""
    try:
        settings = load_settings(
            env_file=None,
            environ=dict(environ),
            validate_secrets=False,
        )
        repository = build_history_repository(settings)
        summary: dict[str, Any] = {
            "enabled": repository.enabled,
            "backend": repository.describe(),
        }
        if repository.enabled:
            history = repository.load()
            summary["history"] = history_summary(history, include_errors=False)
        return summary, ""
    except Exception as exc:  # Diagnostics must never crash the workflow.
        return None, redact_pii_text(str(exc), secrets)[:500]


def _safe_history_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only aggregate, PII-free history fields (never raw error text)."""
    safe: dict[str, Any] = {
        "schema_version": summary.get("schema_version"),
        "revision": summary.get("revision"),
        "updated_at": summary.get("updated_at"),
        "record_count": int(summary.get("record_count", 0) or 0),
        "reported_count": int(summary.get("reported_count", 0) or 0),
        "status_counts": {
            str(key): int(value)
            for key, value in dict(summary.get("status_counts") or {}).items()
        },
        "run_count": int(summary.get("run_count", 0) or 0),
    }
    last_run = summary.get("last_run")
    if isinstance(last_run, Mapping):
        raw_error_count = last_run.get("error_count")
        if raw_error_count is None:
            errors = last_run.get("errors") or []
            raw_error_count = len(errors) if isinstance(errors, list) else 0
        safe["last_run"] = {
            "run_id": str(last_run.get("run_id", "")),
            "started_at": str(last_run.get("started_at", "")),
            "completed_at": last_run.get("completed_at"),
            "discovered_count": int(last_run.get("discovered_count", 0) or 0),
            "verified_count": int(last_run.get("verified_count", 0) or 0),
            "recommended_count": int(last_run.get("recommended_count", 0) or 0),
            "reported_count": int(last_run.get("reported_count", 0) or 0),
            "history_skipped_count": int(last_run.get("history_skipped_count", 0) or 0),
            "quota_status": last_run.get("quota_status"),
            "delivery_status": last_run.get("delivery_status"),
            "error_count": int(raw_error_count or 0),
            "error_categories": [
                str(category)
                for category in (last_run.get("error_categories") or [])
                if isinstance(category, str)
            ][:20],
        }
    return safe


def _sanitize_history_block(history: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(history, dict):
        return history
    cleaned: dict[str, Any] = {
        "enabled": bool(history.get("enabled", False)),
        "backend": str(history.get("backend", "")),
    }
    summary = history.get("history")
    if isinstance(summary, Mapping):
        cleaned["history"] = _safe_history_summary(summary)
    return cleaned


def build_diagnostics_payload(
    environ: Mapping[str, str] | None = None,
    *,
    history_provider: HistoryProvider | None = None,
) -> dict[str, Any]:
    """Build the sanitized diagnostics payload (no files are written)."""
    env = dict(os.environ if environ is None else environ)
    secrets = _redaction_values(env)
    workflow_context = {
        key.lower(): str(env.get(key, ""))
        for key in _CONTEXT_KEYS
        if str(env.get(key, "") or "").strip()
    }
    provider = history_provider or collect_history_diagnostics
    try:
        history, history_error = provider(env, secrets)
    except Exception as exc:  # Injected providers must not break sanitization.
        history, history_error = None, str(exc)
    history = _sanitize_history_block(history)

    payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "workflow": workflow_context,
        "agent_exit_code": _parse_exit_code(env),
        "mock_mode": _parse_mock_mode(env),
        "history": history,
        "history_error": str(history_error or ""),
    }
    sanitized = _sanitize(payload, secrets)
    assert isinstance(sanitized, dict)
    return sanitized


def render_step_summary(payload: Mapping[str, Any]) -> str:
    """Render a concise Markdown summary for `$GITHUB_STEP_SUMMARY`."""
    lines = ["## Internship Agent Run Diagnostics", ""]
    exit_code = payload.get("agent_exit_code")
    if exit_code is None:
        lines.append("- Agent exit code: not captured")
    else:
        lines.append(f"- Agent exit code: `{exit_code}`")

    history = payload.get("history") or {}
    if isinstance(history, dict) and history:
        lines.append(f"- History backend enabled: `{history.get('enabled')}`")
        lines.append(f"- History backend: `{history.get('backend', 'unknown')}`")
        summary = history.get("history") or {}
        if isinstance(summary, dict) and summary:
            lines.append(
                f"- History records: `{summary.get('record_count', 0)}` "
                f"(reported: `{summary.get('reported_count', 0)}`)"
            )
            last_run = summary.get("last_run") or {}
            if isinstance(last_run, dict) and last_run:
                lines.append(
                    "- Last run: "
                    f"quota=`{last_run.get('quota_status')}`, "
                    f"delivery=`{last_run.get('delivery_status')}`, "
                    f"recommended=`{last_run.get('recommended_count')}`, "
                    f"reported=`{last_run.get('reported_count')}`"
                )
                error_count = int(last_run.get("error_count", 0) or 0)
                categories = ", ".join(
                    str(category)
                    for category in (last_run.get("error_categories") or [])
                    if str(category).strip()
                )
                if error_count or categories:
                    lines.append(
                        f"- Last run errors: `{error_count}` "
                        f"(categories: `{categories or 'uncategorized'}`)"
                    )
    history_error = str(payload.get("history_error", "") or "")
    if history_error:
        lines.append(f"- History diagnostics note: {history_error}")
    lines.extend(
        [
            "",
            "No candidate data, generated documents, email addresses, or credentials "
            "are included in this summary.",
            "",
        ]
    )
    return "\n".join(lines)


def write_diagnostics(
    payload: Mapping[str, Any],
    output_dir: str | Path = "diagnostics",
    *,
    step_summary_path: str | Path = "",
) -> Path:
    """Write `run_summary.json` and optionally append the step summary."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "run_summary.json"
    path.write_text(json.dumps(dict(payload), indent=2), encoding="utf-8")

    if step_summary_path:
        summary_path = Path(step_summary_path)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        with summary_path.open("a", encoding="utf-8") as handle:
            handle.write(render_step_summary(payload))
    return path


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """CLI entry point for the GitHub Actions diagnostics step."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory for the sanitized diagnostics artifact (default: diagnostics).",
    )
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    output_dir = args.output_dir or env.get("DIAGNOSTICS_OUTPUT_DIR", "diagnostics")

    try:
        payload = build_diagnostics_payload(env)
        path = write_diagnostics(
            payload,
            output_dir,
            step_summary_path=env.get("GITHUB_STEP_SUMMARY", ""),
        )
    except Exception as exc:
        message = redact_pii_text(str(exc), _redaction_values(env))
        print(
            json.dumps({"status": "diagnostics_error", "error": message}),
            file=err or sys.stderr,
        )
        return 1

    print(
        json.dumps(
            {
                "status": "ok",
                "path": str(path),
                "agent_exit_code": payload.get("agent_exit_code"),
            }
        ),
        file=out or sys.stdout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
