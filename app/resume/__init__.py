"""Resume parsing, identity, strategy, generation, and ATS validation (Phases 3 & 5)."""

from app.resume.generator import (
    build_resume_filenames,
    generate_resume_pair,
    sanitize_filename_part,
)
from app.resume.identity import (
    DEFAULT_IDENTITY_PATH,
    render_professional_identity_markdown,
    write_professional_identity_file,
)
from app.resume.parser import (
    ResumeParseError,
    extract_resume_text,
    parse_resume_file,
    parse_resume_text,
)
from app.resume.profile_store import (
    DEFAULT_PRIVATE_PROFILE_PATH,
    CanonicalProfileBundle,
    apply_user_corrections,
    build_profile_bundle_from_baseline,
    load_profile_bundle,
    merge_parsed_resume_into_profile,
    save_profile_bundle,
)
from app.resume.strategy import (
    FORBIDDEN_FILLER_PHRASES,
    build_resume_plan,
    verify_claim_ledger,
)
from app.resume.validator import validate_generated_resume_pair

__all__ = [
    "CanonicalProfileBundle",
    "DEFAULT_IDENTITY_PATH",
    "DEFAULT_PRIVATE_PROFILE_PATH",
    "FORBIDDEN_FILLER_PHRASES",
    "ResumeParseError",
    "apply_user_corrections",
    "build_profile_bundle_from_baseline",
    "build_resume_filenames",
    "build_resume_plan",
    "extract_resume_text",
    "generate_resume_pair",
    "load_profile_bundle",
    "merge_parsed_resume_into_profile",
    "parse_resume_file",
    "parse_resume_text",
    "render_professional_identity_markdown",
    "sanitize_filename_part",
    "save_profile_bundle",
    "validate_generated_resume_pair",
    "verify_claim_ledger",
    "write_professional_identity_file",
]
