"""Security tests verifying .gitignore covers sensitive files and personal data."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_gitignore_protects_secrets_resumes_and_generated_artifacts() -> None:
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    required_patterns = [
        ".env",
        "credentials.json",
        "token.json",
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
