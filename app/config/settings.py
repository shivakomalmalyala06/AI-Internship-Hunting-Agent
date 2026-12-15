"""Application settings loaded from environment variables and optional .env file."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.utils.validation import is_valid_email_address


class ConfigurationError(ValueError):
    """Raised when application configuration or required secrets are invalid."""


def _parse_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    """Parse a `.env` file using python-dotenv if installed, otherwise stdlib fallback."""
    if not dotenv_path.is_file():
        return {}

    try:
        from dotenv import dotenv_values  # type: ignore[import-not-found]

        raw = dotenv_values(dotenv_path)
        return {k: v for k, v in raw.items() if k and v is not None}
    except ImportError:
        parsed: dict[str, str] = {}
        # utf-8-sig tolerates a UTF-8 BOM written by Windows PowerShell/Notepad.
        for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and (
                (value.startswith('"') and value.endswith('"'))
                or (value.startswith("'") and value.endswith("'"))
            ):
                value = value[1:-1]
            if key:
                parsed[key] = value
        return parsed


def _parse_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"Invalid boolean configuration value: {value!r}")


def _parse_csv(value: Any, default: list[str]) -> list[str]:
    if value is None or value == "":
        return list(default)
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in str(value).split(",") if part.strip()]


DEFAULT_TARGET_ROLES: list[str] = [
    "Java Developer Intern",
    "Java Backend Intern",
    "Spring Boot Intern",
    "Backend Engineering Intern",
    "Full Stack Intern",
    "Software Engineer Intern",
    "SDE Intern",
]
DEFAULT_PREFERRED_LOCATIONS: list[str] = ["Hyderabad", "Remote India", "Bengaluru"]
DEFAULT_RESUME_FORMATS: list[str] = ["pdf", "docx"]
DEFAULT_RUN_DAYS: list[str] = ["MON", "WED", "FRI"]

_NESTED_SECRET_KEYS = {
    "client_secret",
    "refresh_token",
    "access_token",
    "token",
    "id_token",
    "private_key",
}


def _extract_nested_secret_values(raw: str) -> list[str]:
    """Extract sensitive values from JSON credentials for log redaction."""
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


class ScoringWeights(BaseModel):
    """Configurable PRD Section 9 fit scoring weights (must sum to 100)."""

    model_config = ConfigDict(extra="forbid")

    technical_skill_match: int = Field(default=35, ge=0, le=100)
    academic_eligibility: int = Field(default=20, ge=0, le=100)
    project_relevance: int = Field(default=20, ge=0, le=100)
    experience_practical_exposure: int = Field(default=10, ge=0, le=100)
    location_availability: int = Field(default=10, ge=0, le=100)
    preferred_qualifications: int = Field(default=5, ge=0, le=100)

    @model_validator(mode="after")
    def _validate_total(self) -> "ScoringWeights":
        total = (
            self.technical_skill_match
            + self.academic_eligibility
            + self.project_relevance
            + self.experience_practical_exposure
            + self.location_availability
            + self.preferred_qualifications
        )
        if total != 100:
            raise ValueError(f"ScoringWeights must sum to 100 (got {total})")
        return self


class Settings(BaseModel):
    """Validated runtime configuration for the AI Internship Hunting Agent."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # Execution mode & observability
    app_env: Literal["development", "test", "production"] = "development"
    mock_mode: bool = True
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    # API credentials (never logged or serialized in plain text)
    gemini_api_key: SecretStr | None = None
    firecrawl_api_key: SecretStr | None = None

    # Model & free-tier quota guardrails
    gemini_model: str = Field(default="gemini-2.5-flash", min_length=1)
    max_gemini_calls_per_run: int = Field(default=15, ge=1, le=200)
    max_firecrawl_calls_per_run: int = Field(default=20, ge=1, le=200)
    monthly_gemini_call_budget: int = Field(default=300, ge=1, le=10000)
    monthly_firecrawl_call_budget: int = Field(default=250, ge=1, le=10000)

    # Google Workspace (Phase 8)
    google_oauth_token_json: SecretStr | None = None
    google_drive_root_folder: str = Field(default="Internship-Agent", min_length=1)
    gmail_recipient_email: str = ""
    gmail_sender_email: str = ""
    delivery_enabled: bool = True
    gmail_max_retries: int = Field(default=3, ge=1, le=6)
    google_drive_max_retries: int = Field(default=3, ge=1, le=6)

    # Durable job history (Phase 8)
    job_history_backend: Literal["auto", "local", "github", "disabled"] = "auto"
    job_history_path: Path = Field(default=Path("data/private/job_history.json"))
    job_history_dedupe_days: int = Field(default=30, ge=0, le=3650)
    job_history_retention_days: int = Field(default=365, ge=0, le=3650)
    github_token: SecretStr | None = None
    github_repository: str = ""
    github_history_path: str = Field(default="state/job_history.json", min_length=1)
    github_history_branch: str = ""
    github_api_url: str = Field(default="https://api.github.com", min_length=1)
    github_history_max_retries: int = Field(default=3, ge=1, le=6)

    # Storage & outputs
    database_url: str = Field(default="sqlite:///data/local_agent.db", min_length=1)
    generated_output_dir: Path = Field(default=Path("generated"))
    learning_progress_path: Path = Field(
        default=Path("data/private/learning_progress.json")
    )

    # Resume Evolution (Phase 7)
    evolution_window_days: int = Field(default=30, ge=1, le=365)
    evolution_min_unique_jobs_for_gap: int = Field(default=2, ge=2, le=20)
    evolution_max_roadmap_steps: int = Field(default=5, ge=1, le=10)

    # Candidate baseline & preferences
    candidate_name: str = Field(default="Shiva Komal", min_length=1)
    candidate_graduation_year: int = Field(default=2028, ge=2024, le=2035)
    candidate_degree: str = Field(default="B.Tech CSE", min_length=1)
    candidate_cgpa: float = Field(default=7.87, ge=0.0, le=10.0)
    target_roles: list[str] = Field(default_factory=lambda: list(DEFAULT_TARGET_ROLES))
    preferred_locations: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PREFERRED_LOCATIONS)
    )
    allow_other_india_locations: bool = True
    prefer_paid_internships: bool = True
    include_unpaid_if_labelled: bool = True
    jobs_per_report: int = Field(default=4, ge=1, le=10)
    weekly_job_target: int = Field(default=12, ge=1, le=50)
    resume_formats: list[str] = Field(default_factory=lambda: list(DEFAULT_RESUME_FORMATS))
    application_submission_mode: Literal["manual_only"] = "manual_only"
    schedule_timezone: str = Field(default="Asia/Kolkata", min_length=1)
    schedule_run_days: list[str] = Field(default_factory=lambda: list(DEFAULT_RUN_DAYS))
    schedule_target_time: str = Field(default="07:30", pattern=r"^\d{2}:\d{2}$")
    scoring_weights: ScoringWeights = Field(default_factory=ScoringWeights)

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> str:
        return str(value).strip().upper()

    @field_validator("log_format", "app_env", mode="before")
    @classmethod
    def _normalize_lower(cls, value: Any) -> str:
        return str(value).strip().lower()

    @field_validator("gmail_sender_email", mode="before")
    @classmethod
    def _validate_gmail_sender_email(cls, value: Any) -> str:
        candidate = str(value or "").strip()
        if candidate and not is_valid_email_address(candidate):
            raise ValueError("must be a valid email address")
        return candidate

    @field_validator("target_roles", "preferred_locations", mode="before")
    @classmethod
    def _ensure_non_empty_list(cls, value: Any) -> list[str]:
        items = _parse_csv(value, [])
        if not items:
            raise ValueError("must contain at least one entry")
        return items

    @field_validator("resume_formats", mode="before")
    @classmethod
    def _validate_resume_formats(cls, value: Any) -> list[str]:
        items = [fmt.lower() for fmt in _parse_csv(value, DEFAULT_RESUME_FORMATS)]
        allowed = {"pdf", "docx"}
        if not items or not set(items).issubset(allowed):
            raise ValueError(f"resume_formats must be a subset of {sorted(allowed)}")
        return items

    @field_validator("schedule_run_days", mode="before")
    @classmethod
    def _validate_run_days(cls, value: Any) -> list[str]:
        days = [d.upper() for d in _parse_csv(value, DEFAULT_RUN_DAYS)]
        allowed = {"MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"}
        if not days or not set(days).issubset(allowed):
            raise ValueError(f"schedule_run_days must use valid 3-letter codes from {sorted(allowed)}")
        return days

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> "Settings":
        if self.jobs_per_report > self.weekly_job_target:
            raise ValueError("jobs_per_report cannot exceed weekly_job_target")
        return self

    def validate_required_secrets(self) -> None:
        """Fail fast before spending API quota if live mode lacks required credentials."""
        if self.mock_mode:
            return
        missing: list[str] = []
        if not self.gemini_api_key or not self.gemini_api_key.get_secret_value().strip():
            missing.append("GEMINI_API_KEY")
        if not self.firecrawl_api_key or not self.firecrawl_api_key.get_secret_value().strip():
            missing.append("FIRECRAWL_API_KEY")
        if missing:
            raise ConfigurationError(
                f"Live mode (MOCK_MODE=false) requires environment variables: {', '.join(missing)}"
            )

    def get_secret_values(self) -> list[str]:
        """Return non-empty secret strings solely for log redaction."""
        secrets: list[str] = []
        for secret in (
            self.gemini_api_key,
            self.firecrawl_api_key,
            self.google_oauth_token_json,
            self.github_token,
        ):
            if secret is not None:
                raw = secret.get_secret_value().strip()
                if raw:
                    secrets.append(raw)
                    for nested in _extract_nested_secret_values(raw):
                        if nested not in secrets:
                            secrets.append(nested)
        for email in (self.gmail_recipient_email, self.gmail_sender_email):
            address = email.strip()
            if address and address not in secrets:
                secrets.append(address)
        return secrets

    def get_redaction_terms(self) -> list[str]:
        """Return secret, email, and candidate-name terms safe to scrub from output."""
        terms = list(self.get_secret_values())
        name = self.candidate_name.strip()
        if name:
            for term in (name, *name.split()):
                cleaned = term.strip()
                if len(cleaned) >= 2 and cleaned not in terms:
                    terms.append(cleaned)
        return terms

    def safe_summary(self) -> dict[str, Any]:
        """Return a redacted configuration summary safe for logs and CLI output."""
        return {
            "app_env": self.app_env,
            "mock_mode": self.mock_mode,
            "log_level": self.log_level,
            "log_format": self.log_format,
            "gemini_model": self.gemini_model,
            "gemini_api_key": "***configured***" if self.gemini_api_key else "not_set",
            "firecrawl_api_key": "***configured***" if self.firecrawl_api_key else "not_set",
            "max_gemini_calls_per_run": self.max_gemini_calls_per_run,
            "max_firecrawl_calls_per_run": self.max_firecrawl_calls_per_run,
            "database_url": self.database_url,
            "generated_output_dir": str(self.generated_output_dir),
            "learning_progress_path": str(self.learning_progress_path),
            "evolution_window_days": self.evolution_window_days,
            "evolution_min_unique_jobs_for_gap": self.evolution_min_unique_jobs_for_gap,
            "evolution_max_roadmap_steps": self.evolution_max_roadmap_steps,
            "job_history_backend": self.job_history_backend,
            "job_history_path": str(self.job_history_path),
            "job_history_dedupe_days": self.job_history_dedupe_days,
            "job_history_retention_days": self.job_history_retention_days,
            "github_repository": self.github_repository or "not_set",
            "github_history_path": self.github_history_path,
            "github_history_branch": self.github_history_branch or "default",
            "github_token": "***configured***" if self.github_token else "not_set",
            "delivery_enabled": self.delivery_enabled,
            "google_drive_root_folder": self.google_drive_root_folder,
            "google_oauth_token": (
                "***configured***" if self.google_oauth_token_json else "not_set"
            ),
            "gmail_recipient": "***configured***" if self.gmail_recipient_email else "not_set",
            "gmail_sender": (
                "***configured***" if self.gmail_sender_email else "not_set"
            ),
            "gmail_max_retries": self.gmail_max_retries,
            "google_drive_max_retries": self.google_drive_max_retries,
            "candidate_graduation_year": self.candidate_graduation_year,
            "target_roles_count": len(self.target_roles),
            "preferred_locations": list(self.preferred_locations),
            "jobs_per_report": self.jobs_per_report,
            "resume_formats": list(self.resume_formats),
            "application_submission_mode": self.application_submission_mode,
            "schedule": f"{','.join(self.schedule_run_days)} {self.schedule_target_time} {self.schedule_timezone}",
        }


def load_settings(
    env_file: str | Path | None = ".env",
    environ: dict[str, str] | None = None,
    validate_secrets: bool = True,
) -> Settings:
    """Load, merge, and validate configuration from environment variables and `.env`."""
    file_values: dict[str, str] = {}
    if env_file is not None:
        file_values = _parse_dotenv_file(Path(env_file))

    active_env = dict(os.environ) if environ is None else dict(environ)
    merged: dict[str, str] = {**file_values, **active_env}

    def get_val(key: str, default: Any = None) -> Any:
        val = merged.get(key)
        if val is None or val == "":
            return default
        return val

    def get_secret(key: str) -> SecretStr | None:
        val = merged.get(key)
        if val is None or not str(val).strip():
            return None
        return SecretStr(str(val).strip())

    gmail_sender_email = str(get_val("GMAIL_SENDER_EMAIL", "") or "").strip()
    if gmail_sender_email and not is_valid_email_address(gmail_sender_email):
        raise ConfigurationError("GMAIL_SENDER_EMAIL must be a valid email address.")

    try:
        settings = Settings(
            app_env=get_val("APP_ENV", "development"),
            mock_mode=_parse_bool(merged.get("MOCK_MODE"), True),
            log_level=get_val("LOG_LEVEL", "INFO"),
            log_format=get_val("LOG_FORMAT", "json"),
            gemini_api_key=get_secret("GEMINI_API_KEY"),
            firecrawl_api_key=get_secret("FIRECRAWL_API_KEY"),
            gemini_model=get_val("GEMINI_MODEL", "gemini-2.5-flash"),
            max_gemini_calls_per_run=int(get_val("MAX_GEMINI_CALLS_PER_RUN", 15)),
            max_firecrawl_calls_per_run=int(get_val("MAX_FIRECRAWL_CALLS_PER_RUN", 20)),
            monthly_gemini_call_budget=int(get_val("MONTHLY_GEMINI_CALL_BUDGET", 300)),
            monthly_firecrawl_call_budget=int(get_val("MONTHLY_FIRECRAWL_CALL_BUDGET", 250)),
            google_oauth_token_json=get_secret("GOOGLE_OAUTH_TOKEN_JSON"),
            google_drive_root_folder=get_val("GOOGLE_DRIVE_ROOT_FOLDER", "Internship-Agent"),
            gmail_recipient_email=get_val("GMAIL_RECIPIENT_EMAIL", ""),
            gmail_sender_email=gmail_sender_email,
            delivery_enabled=_parse_bool(merged.get("DELIVERY_ENABLED"), True),
            gmail_max_retries=int(get_val("GMAIL_MAX_RETRIES", 3)),
            google_drive_max_retries=int(get_val("GOOGLE_DRIVE_MAX_RETRIES", 3)),
            job_history_backend=get_val("JOB_HISTORY_BACKEND", "auto"),
            job_history_path=Path(
                get_val("JOB_HISTORY_PATH", "data/private/job_history.json")
            ),
            job_history_dedupe_days=int(get_val("JOB_HISTORY_DEDUPE_DAYS", 30)),
            job_history_retention_days=int(
                get_val("JOB_HISTORY_RETENTION_DAYS", 365)
            ),
            github_token=get_secret("GITHUB_TOKEN") or get_secret("GH_TOKEN"),
            github_repository=get_val("GITHUB_REPOSITORY", ""),
            github_history_path=get_val("GITHUB_HISTORY_PATH", "state/job_history.json"),
            github_history_branch=get_val("GITHUB_HISTORY_BRANCH", ""),
            github_api_url=get_val("GITHUB_API_URL", "https://api.github.com"),
            github_history_max_retries=int(get_val("GITHUB_HISTORY_MAX_RETRIES", 3)),
            database_url=get_val("DATABASE_URL", "sqlite:///data/local_agent.db"),
            generated_output_dir=Path(get_val("GENERATED_OUTPUT_DIR", "generated")),
            learning_progress_path=Path(
                get_val("LEARNING_PROGRESS_PATH", "data/private/learning_progress.json")
            ),
            evolution_window_days=int(get_val("EVOLUTION_WINDOW_DAYS", 30)),
            evolution_min_unique_jobs_for_gap=int(
                get_val("EVOLUTION_MIN_UNIQUE_JOBS_FOR_GAP", 2)
            ),
            evolution_max_roadmap_steps=int(get_val("EVOLUTION_MAX_ROADMAP_STEPS", 5)),
            candidate_name=get_val("CANDIDATE_NAME", "Shiva Komal"),
            candidate_graduation_year=int(get_val("CANDIDATE_GRADUATION_YEAR", 2028)),
            candidate_degree=get_val("CANDIDATE_DEGREE", "B.Tech CSE"),
            candidate_cgpa=float(get_val("CANDIDATE_CGPA", 7.87)),
            target_roles=get_val("TARGET_ROLES", DEFAULT_TARGET_ROLES),
            preferred_locations=get_val("PREFERRED_LOCATIONS", DEFAULT_PREFERRED_LOCATIONS),
            allow_other_india_locations=_parse_bool(
                merged.get("ALLOW_OTHER_INDIA_LOCATIONS"), True
            ),
            prefer_paid_internships=_parse_bool(merged.get("PREFER_PAID_INTERNSHIPS"), True),
            include_unpaid_if_labelled=_parse_bool(
                merged.get("INCLUDE_UNPAID_IF_LABELLED"), True
            ),
            jobs_per_report=int(get_val("JOBS_PER_REPORT", 4)),
            weekly_job_target=int(get_val("WEEKLY_JOB_TARGET", 12)),
            resume_formats=get_val("RESUME_FORMATS", DEFAULT_RESUME_FORMATS),
            application_submission_mode=get_val("APPLICATION_SUBMISSION_MODE", "manual_only"),
            schedule_timezone=get_val("SCHEDULE_TIMEZONE", "Asia/Kolkata"),
            schedule_run_days=get_val("SCHEDULE_RUN_DAYS", DEFAULT_RUN_DAYS),
            schedule_target_time=get_val("SCHEDULE_TARGET_TIME", "07:30"),
        )
    except ConfigurationError:
        raise
    except Exception as exc:
        raise ConfigurationError(f"Invalid configuration: {exc}") from exc

    if validate_secrets:
        settings.validate_required_secrets()
    return settings
