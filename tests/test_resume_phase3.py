"""Unit and integration tests for Phase 3 resume parsing, profile evidence, and identity generation."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from app.database.models import (
    ConfirmationStatus,
    ProjectStatus,
    SkillProficiency,
    UserProfileCorrection,
)
from app.main import main
from app.resume.identity import render_professional_identity_markdown, write_professional_identity_file
from app.resume.parser import ResumeParseError, parse_resume_file
from app.resume.profile_store import (
    apply_user_corrections,
    build_profile_bundle_from_baseline,
    load_profile_bundle,
    merge_parsed_resume_into_profile,
    save_profile_bundle,
)


def _create_synthetic_docx(target: Path, lines: list[str]) -> Path:
    """Create a valid minimal DOCX zip archive containing the provided paragraphs."""
    body_xml = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in lines
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("word/document.xml", document_xml)
    return target


def _create_synthetic_pdf(target: Path, lines: list[str]) -> Path:
    """Create a valid minimal single-page PDF with a FlateDecode text stream."""
    text_ops = ["BT", "/F1 11 Tf", "50 750 Td"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            text_ops.append("0 -16 Td")
        text_ops.append(f"({escaped}) Tj")
    text_ops.append("ET")
    stream_data = zlib.compress("\n".join(text_ops).encode("latin-1"))

    objects: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        (
            f"4 0 obj << /Length {len(stream_data)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    target.write_bytes(bytes(pdf))
    return target


def test_parse_synthetic_docx_strips_pii_traces_provenance_and_flags_ambiguity(tmp_path: Path) -> None:
    docx_path = _create_synthetic_docx(
        tmp_path / "synthetic_resume.docx",
        [
            "Shiva Komal",
            "B.Tech CSE Student | Java Backend Developer | synthetic.user@example.com | 9876543210",
            "Education",
            "B.Tech CSE, Narsimhareddy Engineering College (2025-present; CGPA 7.87/10)",
            "Skills",
            "Java, Spring Boot, REST APIs, MySQL, React.js",
            "Projects",
            "SlotEasy - ENT Hospital Appointment System using Java and MySQL",
            "Mind OS - Personal Productivity Management System (In Progress) using Spring Boot",
            "Achievements",
            "Solved 120+ LeetCode problems using Java",
        ],
    )

    parsed = parse_resume_file(docx_path)
    assert parsed.file_format == "docx"
    assert parsed.candidate_name == "Shiva Komal"
    assert parsed.pii_lines_detected == 1

    serialized = parsed.model_dump_json()
    assert "synthetic.user@example.com" not in serialized
    assert "9876543210" not in serialized

    assert any(
        fact.source_file == "synthetic_resume.docx" and "section=projects" in fact.source_passage
        for fact in parsed.facts
    )
    assert any("in-progress" in fact.ambiguity_reason.lower() for fact in parsed.ambiguous_facts)
    assert any("leetcode" in fact.text.lower() for fact in parsed.ambiguous_facts)
    assert any(fact.category == "skills" for fact in parsed.ambiguous_facts)


def test_parse_synthetic_pdf_extracts_sections(tmp_path: Path) -> None:
    pdf_path = _create_synthetic_pdf(
        tmp_path / "synthetic_resume.pdf",
        [
            "Shiva Komal",
            "Java Backend Intern Candidate",
            "Skills",
            "Java, Spring Boot, MySQL",
            "Projects",
            "SlotEasy Hospital Scheduling System",
        ],
    )
    parsed = parse_resume_file(pdf_path)
    assert parsed.file_format == "pdf"
    assert "skills" in parsed.sections
    assert "Java, Spring Boot, MySQL" in parsed.sections["skills"]
    assert "projects" in parsed.sections


def test_text_resume_with_utf8_bom_parses_without_stray_character(
    tmp_path: Path,
) -> None:
    resume_path = tmp_path / "resume.txt"
    resume_path.write_bytes(
        b"\xef\xbb\xbfShiva Komal\n"
        b"B.Tech CSE Student | Java Backend Developer | synthetic.user@example.com\n"
        b"Skills\n"
        b"Java, Spring Boot, MySQL\n"
    )

    parsed = parse_resume_file(resume_path)
    assert parsed.file_format == "txt"
    assert parsed.candidate_name == "Shiva Komal"
    assert "Java" in " ".join(parsed.sections.get("skills", []))


def test_missing_resume_file_raises_parse_error(tmp_path: Path) -> None:
    with pytest.raises(ResumeParseError, match="not found"):
        parse_resume_file(tmp_path / "missing.pdf")


def test_merge_and_apply_user_corrections_and_persist(tmp_path: Path) -> None:
    docx_path = _create_synthetic_docx(
        tmp_path / "resume_extra.docx",
        [
            "Shiva Komal",
            "Skills",
            "Java, Spring Boot, Docker",
            "Projects",
            "Mind OS - In Progress",
        ],
    )
    parsed = parse_resume_file(docx_path)
    bundle = merge_parsed_resume_into_profile(parsed)

    # Docker appeared in parsed resume skills -> added as extracted_unconfirmed
    docker_skill = next(s for s in bundle.profile.skills if s.skill == "Docker")
    assert docker_skill.status == "extracted_unconfirmed"
    assert docker_skill.proficiency == SkillProficiency.SOME_EXPOSURE

    # Mind OS remains IN_PROGRESS unless user confirms completion
    mind_os = next(p for p in bundle.profile.projects if p.name == "Mind OS")
    assert mind_os.status == ProjectStatus.IN_PROGRESS

    # Apply explicit user correction
    ambiguous_fact = bundle.ambiguous_facts[0]
    corrected = apply_user_corrections(
        bundle,
        [
            UserProfileCorrection(
                target_id="skill:Spring Boot",
                action="set_proficiency",
                new_value="STRONG_EVIDENCE",
                note="Confirmed after completing REST controller module",
            ),
            UserProfileCorrection(
                target_id=ambiguous_fact.fact_id,
                action="confirm",
                note="Reviewed and confirmed by user",
            ),
        ],
    )
    spring_skill = next(s for s in corrected.profile.skills if s.skill == "Spring Boot")
    assert spring_skill.proficiency == SkillProficiency.STRONG_EVIDENCE
    assert spring_skill.status == "user_confirmed"
    confirmed_fact = next(f for f in corrected.facts if f.fact_id == ambiguous_fact.fact_id)
    assert confirmed_fact.confirmation_status == ConfirmationStatus.CONFIRMED
    assert confirmed_fact.corrected_by_user is True

    # Round-trip save & load
    profile_path = save_profile_bundle(corrected, tmp_path / "private_profile.json")
    reloaded = load_profile_bundle(profile_path)
    assert reloaded.profile.profile_id == corrected.profile.profile_id


def test_render_and_write_professional_identity_contains_required_sections_and_no_pii(
    tmp_path: Path,
) -> None:
    bundle = build_profile_bundle_from_baseline()
    md = render_professional_identity_markdown(bundle)

    assert "# Professional Identity — Shiva Komal" in md
    assert "Mind OS" in md and "IN_PROGRESS" in md
    assert "SlotEasy" in md
    assert "NPTEL Programming in Java" in md
    assert "120+ problems on LeetCode" in md
    assert "Writing Quality Principles" in md
    assert "[Status:" in md
    assert "@" not in md
    assert not re.search(r"\b\d{10}\b", md)

    out_path = write_professional_identity_file(bundle, output_path=tmp_path / "IDENTITY.md")
    assert out_path.is_file()


def test_cli_build_identity_with_synthetic_resume(tmp_path: Path, capsys) -> None:
    resume_file = _create_synthetic_docx(
        tmp_path / "master_test.docx",
        [
            "Shiva Komal",
            "shiva.private@example.com | 9988776655",
            "Skills",
            "Java, Spring Boot, MySQL",
        ],
    )
    profile_out = tmp_path / "profile.json"
    identity_out = tmp_path / "SHIVA_PROFESSIONAL_IDENTITY.md"

    code = main(
        [
            "--build-identity",
            "--resume-file",
            str(resume_file),
            "--profile-out",
            str(profile_out),
            "--identity-out",
            str(identity_out),
            "--env-file",
            "nonexistent.env",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ok"
    assert payload["pii_lines_stripped"] == 1
    assert "shiva.private@example.com" not in captured.out
    assert "9988776655" not in captured.out
    assert profile_out.is_file()
    assert identity_out.is_file()
