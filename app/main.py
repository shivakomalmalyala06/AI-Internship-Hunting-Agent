"""Main CLI entry point for the AI Internship Hunting Agent."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from app.agent.runner import run_agent
from app.config.settings import ConfigurationError, load_settings
from app.database.history import build_history_repository, history_summary
from app.database.models import LearningProgress
from app.evolution.progress import (
    apply_progress_updates,
    load_learning_progress,
    save_learning_progress,
)
from app.resume.identity import DEFAULT_IDENTITY_PATH, write_professional_identity_file
from app.resume.parser import ResumeParseError, parse_resume_file
from app.resume.profile_store import (
    DEFAULT_PRIVATE_PROFILE_PATH,
    build_profile_bundle_from_baseline,
    merge_parsed_resume_into_profile,
    save_profile_bundle,
)
from app.utils.logging import redact_pii_text


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line flags for local runs and CI workflows."""
    parser = argparse.ArgumentParser(
        prog="ai-internship-hunting-agent",
        description="AI Internship Hunting Agent CLI.",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to optional .env file (default: .env).",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force MOCK_MODE=true regardless of environment variables.",
    )
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate configuration and print a redacted summary, then exit.",
    )
    parser.add_argument(
        "--sample-file",
        default=None,
        help="Optional path to synthetic sample jobs JSON for mock discovery.",
    )
    parser.add_argument(
        "--build-identity",
        action="store_true",
        help="Generate private canonical profile JSON and SHIVA_PROFESSIONAL_IDENTITY.md.",
    )
    parser.add_argument(
        "--resume-file",
        default=None,
        help="Optional path to local PDF/DOCX/text master resume to parse into private profile.",
    )
    parser.add_argument(
        "--profile-out",
        default=str(DEFAULT_PRIVATE_PROFILE_PATH),
        help="Output path for private canonical profile JSON (gitignored).",
    )
    parser.add_argument(
        "--identity-out",
        default=str(DEFAULT_IDENTITY_PATH),
        help="Output path for SHIVA_PROFESSIONAL_IDENTITY.md (gitignored).",
    )
    parser.add_argument(
        "--learning-progress-file",
        default=None,
        help=(
            "Optional JSON file containing user-confirmed LearningProgress updates "
            "(requires user_confirmed_at; Implemented/Demonstrated require evidence)."
        ),
    )
    parser.add_argument(
        "--job-history-file",
        default=None,
        help="Optional local JSON job-history path override (Phase 8 durability checks).",
    )
    parser.add_argument(
        "--show-job-history",
        action="store_true",
        help="Load the configured durable job history and print a PII-free summary.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning an explicit OS exit code."""
    args = parse_args(argv)
    env_override = dict(os.environ)
    if args.mock:
        env_override["MOCK_MODE"] = "true"

    try:
        settings = load_settings(
            env_file=args.env_file,
            environ=env_override,
            validate_secrets=not (
                args.validate_config
                or args.build_identity
                or args.resume_file
                or args.learning_progress_file
                or args.show_job_history
            ),
        )
    except ConfigurationError as exc:
        print(
            json.dumps(
                {"status": "config_error", "error": redact_pii_text(str(exc))}
            ),
            file=sys.stderr,
        )
        return 2

    if args.job_history_file:
        settings.job_history_backend = "local"
        settings.job_history_path = Path(args.job_history_file)

    if args.show_job_history:
        try:
            repository = build_history_repository(settings)
            history = repository.load()
            payload = {
                "status": "ok",
                "backend": repository.describe(),
                "enabled": repository.enabled,
                # CLI output omits raw historical error strings and exposes only
                # counts/error categories so stale PII cannot leak here.
                "history": history_summary(history, include_errors=False),
            }
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "status": "history_error",
                        "error": redact_pii_text(
                            str(exc), settings.get_redaction_terms()
                        ),
                    }
                ),
                file=sys.stderr,
            )
            return 5
        print(json.dumps(payload, indent=2))
        return 0

    if args.validate_config:
        try:
            settings.validate_required_secrets()
        except ConfigurationError as exc:
            print(json.dumps({"status": "config_error", "error": str(exc)}), file=sys.stderr)
            return 2
        print(json.dumps({"status": "ok", "config": settings.safe_summary()}, indent=2))
        return 0

    if args.learning_progress_file:
        try:
            raw = json.loads(
                # utf-8-sig tolerates a BOM from Windows PowerShell/Notepad saves.
                Path(args.learning_progress_file).read_text(encoding="utf-8-sig")
            )
            if isinstance(raw, dict):
                raw = raw.get("progress", [])
            if not isinstance(raw, list):
                raise ValueError(
                    "Learning progress file must contain a JSON list or a 'progress' list."
                )
            updates = [LearningProgress.model_validate(item) for item in raw]
            existing = load_learning_progress(settings.learning_progress_path)
            merged = apply_progress_updates(existing, updates)
            saved_path = save_learning_progress(merged, settings.learning_progress_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(
                json.dumps({"status": "learning_progress_error", "error": str(exc)}),
                file=sys.stderr,
            )
            return 4

        print(
            json.dumps(
                {
                    "status": "ok",
                    "progress_count": len(merged),
                    "path": str(saved_path),
                },
                indent=2,
            )
        )
        return 0

    if args.build_identity or args.resume_file:
        bundle = build_profile_bundle_from_baseline()
        pii_lines_redacted = 0
        if args.resume_file:
            try:
                parsed = parse_resume_file(
                    args.resume_file,
                    default_candidate_name=settings.candidate_name,
                )
            except ResumeParseError as exc:
                print(json.dumps({"status": "resume_parse_error", "error": str(exc)}), file=sys.stderr)
                return 3
            pii_lines_redacted = parsed.pii_lines_detected
            bundle = merge_parsed_resume_into_profile(parsed, base_bundle=bundle)

        profile_path = save_profile_bundle(bundle, path=args.profile_out)
        identity_path = write_professional_identity_file(
            bundle,
            output_path=args.identity_out,
            settings=settings,
        )
        print(
            json.dumps(
                {
                    "status": "ok",
                    "profile_id": bundle.profile.profile_id,
                    "facts_count": len(bundle.facts),
                    "ambiguous_count": len(bundle.ambiguous_facts),
                    "pii_lines_stripped": pii_lines_redacted,
                    "profile_path": str(profile_path),
                    "identity_path": str(identity_path),
                },
                indent=2,
            )
        )
        return 0

    sample_path = Path(args.sample_file) if args.sample_file else None
    run_record = run_agent(settings, sample_jobs_path=sample_path)
    # Redact configured secrets, candidate PII, emails, and resume filenames as a
    # final safeguard before CI logs capture stdout.
    print(
        redact_pii_text(
            run_record.model_dump_json(indent=2), settings.get_redaction_terms()
        )
    )
    return 0 if run_record.quota_status == "ok" and not run_record.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
