"""Integration tests for CLI entry point and Phase 1 mock smoke pipeline."""

from __future__ import annotations

import json
from pathlib import Path

from app.agent.runner import run_agent
from app.config.settings import load_settings
from app.discovery.mock_firecrawl import MockFirecrawlClient
from app.intelligence.mock_gemini import MockGeminiClient
from app.main import main

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"


def test_cli_validate_config_succeeds(capsys) -> None:
    exit_code = main(["--validate-config", "--env-file", "nonexistent.env"])
    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ok"
    assert payload["config"]["mock_mode"] is True


def test_cli_mock_run_executes_without_credentials(capsys, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(PROJECT_ROOT)
    monkeypatch.setenv("GENERATED_OUTPUT_DIR", str(tmp_path / "generated"))
    exit_code = main(["--mock", "--env-file", "nonexistent.env"])
    assert exit_code == 0

    captured = capsys.readouterr()
    # Last JSON object printed by main() is the RunRecord summary
    last_brace = captured.out.rfind("\n{")
    summary_raw = captured.out[last_brace:].strip() if last_brace != -1 else captured.out.strip()
    summary = json.loads(summary_raw)

    assert summary["run_id"].startswith("run_")
    assert summary["quota_status"] == "ok"
    assert summary["counts"]["discovered"] == 6
    assert summary["counts"]["deduplicated"] == 5
    assert summary["counts"]["verified"] == 3
    assert summary["counts"]["recommended"] == 3
    assert summary["counts"]["rejected"] == 2
    assert summary["counts"]["generated_pdf"] == 3
    assert summary["counts"]["generated_docx"] == 3
    assert summary["counts"]["validation_failures"] == 0


def test_cli_learning_progress_file_accepts_utf8_bom(
    capsys, monkeypatch, tmp_path: Path
) -> None:
    progress_file = tmp_path / "progress.json"
    progress_file.write_bytes(
        b'\xef\xbb\xbf[{"skill":"Docker","status":"Learning",'
        b'"user_confirmed_at":"2026-12-14T00:00:00Z"}]'
    )
    monkeypatch.setenv("LEARNING_PROGRESS_PATH", str(tmp_path / "stored_progress.json"))

    exit_code = main(
        ["--learning-progress-file", str(progress_file), "--env-file", "nonexistent.env"]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["progress_count"] == 1


def test_runner_handles_quota_exhaustion_gracefully(tmp_path: Path) -> None:
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={"MOCK_MODE": "true", "GENERATED_OUTPUT_DIR": str(tmp_path / "generated")},
    )
    discovery = MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS, simulate_quota_error=True)
    llm = MockGeminiClient()

    record = run_agent(settings, discovery_client=discovery, llm_client=llm)
    assert record.quota_status == "exhausted"
    assert len(record.errors) == 1
    assert record.errors[0]["category"] == "quota_exceeded"
