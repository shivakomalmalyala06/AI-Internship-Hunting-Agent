"""Unit tests for configuration loading, validation, and secret safety."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config.settings import ConfigurationError, load_settings


def test_load_settings_defaults_without_env_file(tmp_path: Path) -> None:
    missing_env = tmp_path / ".env.missing"
    settings = load_settings(env_file=missing_env, environ={})

    assert settings.mock_mode is True
    assert settings.candidate_name == "Shiva Komal"
    assert settings.candidate_graduation_year == 2028
    assert settings.application_submission_mode == "manual_only"
    assert "Hyderabad" in settings.preferred_locations
    assert set(settings.resume_formats) == {"pdf", "docx"}


def test_load_settings_from_dotenv_and_env_override(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "MOCK_MODE=true",
                "JOBS_PER_REPORT=3",
                "PREFERRED_LOCATIONS=Hyderabad,Bengaluru",
            ]
        ),
        encoding="utf-8",
    )
    settings = load_settings(
        env_file=env_file,
        environ={"JOBS_PER_REPORT": "4"},
    )
    assert settings.jobs_per_report == 4
    assert settings.preferred_locations == ["Hyderabad", "Bengaluru"]


def test_load_settings_from_dotenv_with_utf8_bom(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_bytes(
        b"\xef\xbb\xbfPREFERRED_LOCATIONS=Hyderabad\nMOCK_MODE=true\n"
    )
    settings = load_settings(env_file=env_file, environ={})
    assert settings.preferred_locations == ["Hyderabad"]


def test_live_mode_requires_api_keys(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="GEMINI_API_KEY"):
        load_settings(
            env_file=tmp_path / "missing.env",
            environ={"MOCK_MODE": "false"},
        )


def test_live_mode_succeeds_with_keys_and_masks_summary(tmp_path: Path) -> None:
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "false",
            "GEMINI_API_KEY": "AIzaSyTestKey1234567890abcdef",
            "FIRECRAWL_API_KEY": "fc-testkey-1234567890",
        },
    )
    summary = settings.safe_summary()
    assert summary["gemini_api_key"] == "***configured***"
    assert summary["firecrawl_api_key"] == "***configured***"
    assert "AIzaSyTestKey" not in str(summary)
    assert "fc-testkey" not in str(summary)


def test_rejects_auto_submission_mode(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        load_settings(
            env_file=tmp_path / "missing.env",
            environ={"APPLICATION_SUBMISSION_MODE": "auto"},
        )


def test_rejects_jobs_per_report_exceeding_weekly_target(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        load_settings(
            env_file=tmp_path / "missing.env",
            environ={"JOBS_PER_REPORT": "10", "WEEKLY_JOB_TARGET": "5"},
        )


def test_gmail_sender_email_accepts_blank_or_valid_and_masks_summary(
    tmp_path: Path,
) -> None:
    blank = load_settings(
        env_file=tmp_path / "missing.env",
        environ={"GMAIL_SENDER_EMAIL": "   "},
    )
    assert blank.gmail_sender_email == ""
    assert blank.safe_summary()["gmail_sender"] == "not_set"

    configured = load_settings(
        env_file=tmp_path / "missing.env",
        environ={"GMAIL_SENDER_EMAIL": "alerts@example.com"},
    )
    assert configured.gmail_sender_email == "alerts@example.com"
    assert configured.safe_summary()["gmail_sender"] == "***configured***"
    assert "alerts@example.com" not in str(configured.safe_summary())


@pytest.mark.parametrize(
    "bad_sender",
    [
        "not-an-email",
        "Name <alerts@example.com>",
        "alerts@example.com\r\nBcc: evil@example.com",
        "a@b",
    ],
)
def test_gmail_sender_email_rejects_invalid_values(
    tmp_path: Path, bad_sender: str
) -> None:
    with pytest.raises(ConfigurationError, match="GMAIL_SENDER_EMAIL"):
        load_settings(
            env_file=tmp_path / "missing.env",
            environ={"GMAIL_SENDER_EMAIL": bad_sender},
        )
