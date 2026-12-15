"""Security tests verifying .gitignore covers sensitive files and personal data."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_oauth_helper() -> ModuleType:
    path = PROJECT_ROOT / "scripts" / "google_oauth_setup.py"
    spec = importlib.util.spec_from_file_location("google_oauth_setup_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gitignore_protects_secrets_resumes_and_generated_artifacts() -> None:
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    required_patterns = [
        ".env",
        "credentials.json",
        "client_secret.json",
        "client_secret_*.json",
        "token.json",
        "oauth_token.json",
        "*_token.json",
        "google_token.json",
        "*Shiva_Komal_Resume*",
        "*master_resume*",
        "SHIVA_PROFESSIONAL_IDENTITY.md",
        "generated/*",
        "*.pdf",
        "*.docx",
        "*.db",
        ".venv/",
    ]
    for pattern in required_patterns:
        assert pattern in gitignore, f"Missing security pattern in .gitignore: {pattern}"
    assert "state/job_history.json" not in gitignore


def test_oauth_helper_requests_only_least_privilege_scopes() -> None:
    helper = _load_oauth_helper()
    assert set(helper.SCOPES) == {
        "https://www.googleapis.com/auth/drive.file",
        "https://www.googleapis.com/auth/gmail.send",
    }


def test_oauth_helper_default_output_is_outside_repository(
    tmp_path: Path, capsys
) -> None:
    helper = _load_oauth_helper()
    default_path = helper.default_output_path()
    assert default_path == Path.home() / "google_token.json"
    assert not helper.is_inside_repository(default_path)
    assert helper.is_inside_repository(PROJECT_ROOT / "google_token.json")
    assert not helper.is_inside_repository(
        tmp_path / "nested" / "google_token.json"
    )

    client_secrets = tmp_path / "client_secret_test.json"
    client_secrets.write_text("{}", encoding="utf-8")
    exit_code = helper.main(
        [
            "--client-secrets",
            str(client_secrets),
            "--out",
            str(PROJECT_ROOT / "google_token_should_not_write.json"),
        ]
    )
    assert exit_code == 2
    assert "Refusing to write the OAuth token inside the repository" in capsys.readouterr().err
    assert not (PROJECT_ROOT / "google_token_should_not_write.json").exists()
