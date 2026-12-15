"""Single-column, ATS-friendly DOCX and PDF resume generator (PRD Sections 7.3 & 7.4)."""

from __future__ import annotations

import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from app.database.models import ProjectStatus, ResumeArtifact, ResumePlan
from app.utils.pdf_writer import write_structured_pdf


def sanitize_filename_part(value: str) -> str:
    """Convert company or role title into a safe PascalCase/underscore filename token."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (value or "").strip()).strip("_")
    return cleaned or "Unknown"


def build_resume_filenames(company: str, role: str) -> tuple[str, str]:
    """Return PRD Section 7.4 filename pair: Company_Role_Shiva_Resume.docx/.pdf."""
    safe_company = sanitize_filename_part(company)
    safe_role = sanitize_filename_part(role)
    stem = f"{safe_company}_{safe_role}_Shiva_Resume"
    return f"{stem}.docx", f"{stem}.pdf"


def _to_ascii_safe(text: str) -> str:
    """Normalize punctuation for clean single-column Latin-1 PDF Type1 rendering."""
    return (
        text.replace("—", "-")
        .replace("–", "-")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("•", "-")
    )


def _plan_to_structured_blocks(
    plan: ResumePlan,
    private_contact_header: str | None = None,
) -> list[tuple[str, str]]:
    """Build ordered (block_type, text) tuples shared identically by DOCX and PDF."""
    blocks: list[tuple[str, str]] = [
        ("name", plan.candidate_name),
        ("headline", plan.headline),
    ]
    if private_contact_header and private_contact_header.strip():
        blocks.append(("contact", private_contact_header.strip()))

    if plan.summary:
        blocks.append(("heading", "SUMMARY"))
        blocks.append(("body", plan.summary))

    if plan.skill_groups:
        blocks.append(("heading", "TECHNICAL SKILLS"))
        for cat, items in plan.skill_groups.items():
            blocks.append(("bullet", f"{cat}: {', '.join(items)}"))

    if plan.selected_projects:
        blocks.append(("heading", "PROJECTS"))
        for proj in plan.selected_projects:
            status_label = "In Progress" if proj.status == ProjectStatus.IN_PROGRESS else "Completed"
            blocks.append(("subheading", f"{proj.name} ({status_label}) | {', '.join(proj.technologies)}"))
            blocks.append(("bullet", proj.summary))
            for feat in proj.verified_features:
                blocks.append(("bullet", feat))

    if plan.education_lines:
        blocks.append(("heading", "EDUCATION"))
        for line in plan.education_lines:
            blocks.append(("bullet", line))

    if plan.certification_achievement_lines:
        blocks.append(("heading", "CERTIFICATIONS & ACHIEVEMENTS"))
        for line in plan.certification_achievement_lines:
            blocks.append(("bullet", line))

    return blocks


def _write_docx_file(
    blocks: list[tuple[str, str]],
    output_path: Path,
    *,
    job_id: str,
    generated_at: datetime,
) -> None:
    """Generate a single-column DOCX using python-docx or stdlib OpenXML fallback."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_comment = f"job_id={job_id}; generated_at={generated_at.isoformat()}"

    try:
        from docx import Document  # type: ignore[import-not-found]
        from docx.shared import Inches, Pt  # type: ignore[import-not-found]

        doc = Document()
        for section in doc.sections:
            section.top_margin = Inches(0.6)
            section.bottom_margin = Inches(0.6)
            section.left_margin = Inches(0.7)
            section.right_margin = Inches(0.7)

        doc.core_properties.title = f"Resume - {job_id}"
        doc.core_properties.comments = metadata_comment

        normal_style = doc.styles["Normal"]
        normal_style.font.name = "Calibri"
        normal_style.font.size = Pt(10.5)

        for kind, text in blocks:
            if kind == "name":
                p = doc.add_paragraph()
                run = p.add_run(text)
                run.bold = True
                run.font.size = Pt(16)
            elif kind == "headline":
                p = doc.add_paragraph(text)
            elif kind == "contact":
                doc.add_paragraph(text)
            elif kind == "heading":
                p = doc.add_paragraph()
                run = p.add_run(text)
                run.bold = True
                run.font.size = Pt(11.5)
            elif kind == "subheading":
                p = doc.add_paragraph()
                run = p.add_run(text)
                run.bold = True
            elif kind == "bullet":
                doc.add_paragraph(f"- {text}")
            else:
                doc.add_paragraph(text)

        doc.save(str(output_path))
        return
    except ImportError:
        pass

    # Pure-Python OpenXML DOCX fallback (single-column paragraphs, Calibri font, metadata in core.xml)
    paragraphs_xml: list[str] = []
    for kind, text in blocks:
        safe_text = escape(text)
        if kind in {"name", "heading", "subheading"}:
            size_half_pt = "32" if kind == "name" else ("23" if kind == "heading" else "21")
            paragraphs_xml.append(
                "<w:p><w:r><w:rPr>"
                '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>'
                f"<w:b/><w:sz w:val=\"{size_half_pt}\"/>"
                f"</w:rPr><w:t>{safe_text}</w:t></w:r></w:p>"
            )
        else:
            line_text = f"- {safe_text}" if kind == "bullet" else safe_text
            paragraphs_xml.append(
                "<w:p><w:r><w:rPr>"
                '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>'
                '<w:sz w:val="21"/>'
                f"</w:rPr><w:t>{line_text}</w:t></w:r></w:p>"
            )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(paragraphs_xml)}<w:sectPr/></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
        'Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{escape(f'Resume {job_id}')}</dc:title>"
        f"<dc:description>{escape(metadata_comment)}</dc:description>"
        "</cp:coreProperties>"
    )

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("docProps/core.xml", core_xml)


def _write_pdf_file(
    blocks: list[tuple[str, str]],
    output_path: Path,
    *,
    job_id: str,
    generated_at: datetime,
) -> None:
    """Generate a single-column Helvetica PDF using the shared PDF writer."""
    metadata_subject = f"job_id={job_id}; generated_at={generated_at.isoformat()}"
    write_structured_pdf(
        blocks,
        output_path,
        title=f"Resume - {job_id}",
        subject=metadata_subject,
    )


def generate_resume_pair(
    plan: ResumePlan,
    output_dir: str | Path,
    *,
    formats: list[str] | tuple[str, ...] = ("pdf", "docx"),
    version: str = "1.0.0",
    private_contact_header: str | None = None,
) -> ResumeArtifact:
    """Generate consistent ATS-friendly DOCX and PDF resume artifacts for a selected job."""
    now = datetime.now(timezone.utc)
    docx_name, pdf_name = build_resume_filenames(plan.company, plan.role_title)
    role_folder = f"{sanitize_filename_part(plan.company)}-{sanitize_filename_part(plan.role_title)}"
    target_dir = Path(output_dir) / "Tailored-Resumes" / role_folder
    target_dir.mkdir(parents=True, exist_ok=True)

    blocks = _plan_to_structured_blocks(plan, private_contact_header=private_contact_header)

    docx_path = target_dir / docx_name
    pdf_path = target_dir / pdf_name

    fmt_set = {f.lower() for f in formats}
    if "docx" in fmt_set:
        _write_docx_file(blocks, docx_path, job_id=plan.job_id, generated_at=now)
    if "pdf" in fmt_set:
        _write_pdf_file(blocks, pdf_path, job_id=plan.job_id, generated_at=now)

    return ResumeArtifact(
        job_id=plan.job_id,
        pdf_path_or_url=str(pdf_path) if "pdf" in fmt_set else "",
        docx_path_or_url=str(docx_path) if "docx" in fmt_set else "",
        version=version,
        validation_status="PENDING_VALIDATION",
        created_at=now,
    )
