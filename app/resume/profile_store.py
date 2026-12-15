"""Canonical candidate profile storage, provenance tracking, and user corrections."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.database.models import (
    CandidateProfile,
    ConfirmationStatus,
    ParsedResumeResult,
    ProfileFactRecord,
    ProjectStatus,
    SkillEvidence,
    SkillProficiency,
    UserProfileCorrection,
    build_initial_candidate_profile,
)

DEFAULT_PRIVATE_PROFILE_PATH = Path("data/private/candidate_profile.json")

_CANONICAL_KNOWN_SKILLS: tuple[tuple[str, str], ...] = (
    ("Java", "Programming"),
    ("JavaScript", "Programming/Frontend"),
    ("TypeScript", "Programming/Frontend"),
    ("SQL", "Programming/Database"),
    ("Spring Boot", "Backend"),
    ("Spring Data JPA", "Backend"),
    ("REST APIs", "Backend"),
    ("JDBC", "Backend"),
    ("React.js", "Frontend"),
    ("HTML", "Frontend"),
    ("CSS", "Frontend"),
    ("MySQL", "Database"),
    ("PostgreSQL", "Database"),
    ("Data Structures & Algorithms", "CS Fundamentals"),
    ("OOP", "CS Fundamentals"),
    ("DBMS", "CS Fundamentals"),
    ("Git", "Tools"),
    ("GitHub", "Tools"),
    ("Docker", "Tools"),
    ("Gemini API", "AI / Cloud"),
    ("Firebase", "AI / Cloud"),
    ("Firestore", "AI / Cloud"),
)


class CanonicalProfileBundle(BaseModel):
    """Canonical profile paired with traceable, reviewable fact records."""

    model_config = ConfigDict(extra="forbid")

    profile: CandidateProfile
    facts: list[ProfileFactRecord] = Field(default_factory=list)

    @property
    def ambiguous_facts(self) -> list[ProfileFactRecord]:
        return [
            fact
            for fact in self.facts
            if fact.confirmation_status == ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW
        ]


def _fact_id(category: str, text: str) -> str:
    digest = hashlib.sha256(f"{category}|{text.strip().lower()}".encode("utf-8")).hexdigest()[:10]
    return f"fact_{category}_{digest}"


def build_profile_bundle_from_baseline(
    profile: CandidateProfile | None = None,
) -> CanonicalProfileBundle:
    """Create a traceable CanonicalProfileBundle from the PRD baseline profile."""
    base = profile or build_initial_candidate_profile()
    facts: list[ProfileFactRecord] = []

    for ed in base.education:
        text = (
            f"{ed.degree}, {ed.institution} ({ed.period}; "
            f"CGPA {ed.cgpa}/10; status: {ed.status})"
        )
        facts.append(
            ProfileFactRecord(
                fact_id=_fact_id("education", text),
                category="education",
                text=text,
                source_file=ed.source,
                source_passage=f"PRD Section 2 Education: {ed.degree}",
                confirmation_status=ConfirmationStatus.CONFIRMED,
            )
        )

    for proj in base.projects:
        status = (
            ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW
            if proj.status == ProjectStatus.IN_PROGRESS
            else ConfirmationStatus.CONFIRMED
        )
        reason = (
            "Project is currently In Progress; confirm completion before marking completed."
            if proj.status == ProjectStatus.IN_PROGRESS
            else ""
        )
        text = f"{proj.name} [{proj.status.value}]: {proj.summary}"
        facts.append(
            ProfileFactRecord(
                fact_id=_fact_id("projects", proj.name),
                category="projects",
                text=text,
                source_file=proj.source,
                source_passage=f"PRD Section 2 Project: {proj.name}",
                confirmation_status=status,
                ambiguity_reason=reason,
            )
        )

    for sk in base.skills:
        status = (
            ConfirmationStatus.CONFIRMED
            if sk.proficiency == SkillProficiency.STRONG_EVIDENCE
            else ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW
        )
        reason = (
            ""
            if sk.proficiency == SkillProficiency.STRONG_EVIDENCE
            else "Proficiency level inferred as baseline exposure; confirm exact proficiency."
        )
        facts.append(
            ProfileFactRecord(
                fact_id=_fact_id("skills", sk.skill),
                category="skills",
                text=f"{sk.skill} ({sk.proficiency.value}) - {sk.evidence}",
                source_file=sk.source,
                source_passage=f"PRD Section 2 Skill: {sk.skill}",
                confirmation_status=status,
                ambiguity_reason=reason,
            )
        )

    for vf in base.verified_facts:
        is_leetcode = "leetcode" in vf.lower()
        facts.append(
            ProfileFactRecord(
                fact_id=_fact_id("achievements", vf),
                category="achievements",
                text=vf,
                source_file=base.source,
                source_passage=f"PRD Section 2 Verified Fact: {vf}",
                confirmation_status=ConfirmationStatus.CONFIRMED,
                ambiguity_reason=(
                    "Do not infer difficulty distribution, topic counts, or contest rating."
                    if is_leetcode
                    else ""
                ),
            )
        )

    return CanonicalProfileBundle(profile=base, facts=facts)


def merge_parsed_resume_into_profile(
    parsed: ParsedResumeResult,
    base_bundle: CanonicalProfileBundle | None = None,
) -> CanonicalProfileBundle:
    """Merge extracted resume facts into the canonical profile without fabricating claims."""
    bundle = (
        base_bundle.model_copy(deep=True)
        if base_bundle is not None
        else build_profile_bundle_from_baseline()
    )
    profile = bundle.profile

    existing_ids = {fact.fact_id for fact in bundle.facts}
    existing_texts = {fact.text.strip().lower() for fact in bundle.facts}
    for fact in parsed.facts:
        if fact.fact_id not in existing_ids and fact.text.strip().lower() not in existing_texts:
            bundle.facts.append(fact)
            existing_ids.add(fact.fact_id)
            existing_texts.add(fact.text.strip().lower())

    # Detect explicitly mentioned skills in parsed skills section without inventing proficiency
    skills_blob = " ".join(parsed.sections.get("skills", [])).lower()
    existing_skills = {sk.skill.lower() for sk in profile.skills}
    if skills_blob:
        for skill_name, category in _CANONICAL_KNOWN_SKILLS:
            if skill_name.lower() in skills_blob and skill_name.lower() not in existing_skills:
                profile.skills.append(
                    SkillEvidence(
                        skill=skill_name,
                        category=category,
                        proficiency=SkillProficiency.SOME_EXPOSURE,
                        status="extracted_unconfirmed",
                        evidence=f"Extracted from {parsed.source_file} skills section",
                        source=parsed.source_file,
                    )
                )
                existing_skills.add(skill_name.lower())

    profile.updated_at = datetime.now(timezone.utc)
    return bundle


def apply_user_corrections(
    bundle: CanonicalProfileBundle,
    corrections: list[UserProfileCorrection],
) -> CanonicalProfileBundle:
    """Apply explicit user confirmations or corrections with full auditability."""
    updated = bundle.model_copy(deep=True)
    now = datetime.now(timezone.utc)

    for corr in corrections:
        target = corr.target_id.strip()
        action = corr.action.strip().lower()

        if action in {"confirm", "update_text"}:
            matched = False
            for fact in updated.facts:
                if fact.fact_id == target:
                    matched = True
                    if action == "update_text" and corr.new_value.strip():
                        fact.text = corr.new_value.strip()
                        fact.confirmation_status = ConfirmationStatus.USER_CORRECTED
                    else:
                        fact.confirmation_status = ConfirmationStatus.CONFIRMED
                    fact.corrected_by_user = True
                    fact.ambiguity_reason = corr.note or ""
                    fact.updated_at = corr.confirmed_at or now
            if not matched:
                raise ValueError(f"Unknown fact target_id for correction: {target}")

        elif action == "set_proficiency":
            skill_key = target.removeprefix("skill:").strip().lower()
            new_prof = SkillProficiency(corr.new_value.strip().upper())
            matched_skill = False
            for sk in updated.profile.skills:
                if sk.skill.lower() == skill_key:
                    matched_skill = True
                    sk.proficiency = new_prof
                    sk.status = "user_confirmed"
                    sk.confirmed_at = corr.confirmed_at or now
                    if corr.note:
                        sk.evidence = f"{sk.evidence} | User note: {corr.note}"
            if not matched_skill:
                raise ValueError(f"Unknown skill target for proficiency update: {target}")

            # Sync corresponding skill fact record if present
            for fact in updated.facts:
                if fact.category == "skills" and fact.text.lower().startswith(f"{skill_key} ("):
                    fact.confirmation_status = ConfirmationStatus.USER_CORRECTED
                    fact.corrected_by_user = True
                    fact.ambiguity_reason = ""
                    fact.updated_at = now

        elif action == "set_project_status":
            proj_key = target.removeprefix("project:").strip().lower()
            new_status = ProjectStatus(corr.new_value.strip().upper())
            matched_proj = False
            for proj in updated.profile.projects:
                if proj.name.lower() == proj_key:
                    matched_proj = True
                    proj.status = new_status
            if not matched_proj:
                raise ValueError(f"Unknown project target for status update: {target}")

            for fact in updated.facts:
                if fact.category == "projects" and fact.text.lower().startswith(f"{proj_key} ["):
                    fact.confirmation_status = ConfirmationStatus.USER_CORRECTED
                    fact.corrected_by_user = True
                    fact.ambiguity_reason = corr.note or ""
                    fact.updated_at = now
        else:
            raise ValueError(f"Unsupported correction action: {corr.action}")

    updated.profile.updated_at = now
    return updated


def save_profile_bundle(
    bundle: CanonicalProfileBundle,
    path: str | Path = DEFAULT_PRIVATE_PROFILE_PATH,
) -> Path:
    """Persist the canonical profile bundle JSON to a private gitignored location."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    return target


def load_profile_bundle(
    path: str | Path = DEFAULT_PRIVATE_PROFILE_PATH,
) -> CanonicalProfileBundle:
    """Load a previously saved CanonicalProfileBundle from disk."""
    target = Path(path)
    raw = json.loads(target.read_text(encoding="utf-8"))
    return CanonicalProfileBundle.model_validate(raw)
