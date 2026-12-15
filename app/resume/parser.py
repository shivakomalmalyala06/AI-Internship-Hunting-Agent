"""Master resume parser (PDF, DOCX, TXT/MD) with source provenance and ambiguity flagging."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

from app.database.models import ConfirmationStatus, ParsedResumeResult, ProfileFactRecord

class ResumeParseError(RuntimeError):
    """Raised when a master resume cannot be read or parsed."""


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+91[\s-]?)?\b[6-9]\d{9}\b|\b\d{10}\b")
_PERSONAL_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:linkedin\.com/in|github\.com)/[^\s|,;]+", re.IGNORECASE
)

_SECTION_ALIASES: dict[str, str] = {
    "summary": "summary",
    "profile": "summary",
    "objective": "summary",
    "education": "education",
    "academic": "education",
    "skills": "skills",
    "technical skills": "skills",
    "core competencies": "skills",
    "projects": "projects",
    "academic projects": "projects",
    "certifications": "certifications",
    "certificates": "certifications",
    "achievements": "achievements",
    "accomplishments": "achievements",
    "coding practice": "achievements",
    "experience": "experience",
    "internship": "experience",
    "work experience": "experience",
}

_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_TEXT_OP_RE = re.compile(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj|\[(.*?)\]\s*TJ", re.DOTALL)
_PDF_ARRAY_STR_RE = re.compile(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)")


def _make_fact_id(category: str, text: str) -> str:
    digest = hashlib.sha256(f"{category}|{text.strip().lower()}".encode("utf-8")).hexdigest()[:10]
    return f"fact_{category}_{digest}"


def _contains_pii(line: str) -> bool:
    return bool(
        _EMAIL_RE.search(line)
        or _PHONE_RE.search(line)
        or _PERSONAL_URL_RE.search(line)
    )


def _strip_pii_fragments(line: str) -> tuple[str, bool]:
    """Remove private contact tokens from a line while reporting whether PII was present."""
    had_pii = _contains_pii(line)
    if not had_pii:
        return line, False
    cleaned = _EMAIL_RE.sub("", line)
    cleaned = _PHONE_RE.sub("", cleaned)
    cleaned = _PERSONAL_URL_RE.sub("", cleaned)
    cleaned = re.sub(r"[|•·]{2,}", "|", cleaned).strip(" |•·,-")
    return cleaned, True


def _extract_docx_text(path: Path) -> str:
    """Extract text from a DOCX file via python-docx or stdlib XML fallback."""
    try:
        from docx import Document  # type: ignore[import-not-found]
    except ImportError:
        Document = None  # type: ignore[assignment]
    if Document is not None:
        try:
            doc = Document(str(path))
            lines: list[str] = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join(
                        cell.text.strip() for cell in row.cells if cell.text.strip()
                    )
                    if row_text:
                        lines.append(row_text)
            return "\n".join(lines)
        except Exception:
            # python-docx can reject minimal/partially-specified OOXML packages;
            # fall back to reading the document XML directly below.
            pass

    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        raise ResumeParseError(f"Invalid DOCX archive: {path.name}") from exc

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ResumeParseError(f"Invalid DOCX document XML: {path.name}") from exc
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: list[str] = []
    for p in root.findall(".//w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        joined = "".join(texts).strip()
        if joined:
            paragraphs.append(joined)
    return "\n".join(paragraphs)


def _unescape_pdf_literal(raw: str) -> str:
    return (
        raw.replace(r"\(", "(")
        .replace(r"\)", ")")
        .replace(r"\\", "\\")
        .replace(r"\n", " ")
        .replace(r"\r", " ")
    )


def _extract_pdf_text_fallback(raw_bytes: bytes) -> str:
    """Best-effort pure-Python PDF text extraction for uncompressed or Flate streams."""
    chunks: list[str] = []
    streams = _PDF_STREAM_RE.findall(raw_bytes) or [raw_bytes]
    for stream in streams:
        decoded_bytes = stream
        try:
            decoded_bytes = zlib.decompress(stream)
        except zlib.error:
            pass
        text = decoded_bytes.decode("latin-1", errors="ignore")
        for match in _PDF_TEXT_OP_RE.finditer(text):
            tj, tj_arr = match.group(1), match.group(2)
            if tj is not None:
                val = _unescape_pdf_literal(tj).strip()
                if val:
                    chunks.append(val)
            elif tj_arr is not None:
                parts = [_unescape_pdf_literal(p) for p in _PDF_ARRAY_STR_RE.findall(tj_arr)]
                joined = "".join(parts).strip()
                if joined:
                    chunks.append(joined)
    return "\n".join(chunks)


def _extract_pdf_text(path: Path) -> str:
    """Extract text from a PDF file via pypdf or stdlib stream fallback."""
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(str(path))
        pages_text = [page.extract_text() or "" for page in reader.pages]
        combined = "\n".join(pages_text).strip()
        if combined:
            return combined
    except ImportError:
        pass
    except Exception as exc:
        raise ResumeParseError(f"Failed to read PDF {path.name}: {exc}") from exc

    raw_bytes = path.read_bytes()
    fallback_text = _extract_pdf_text_fallback(raw_bytes).strip()
    if not fallback_text:
        raise ResumeParseError(
            f"Could not extract text from PDF {path.name}. Install pypdf for complex PDFs."
        )
    return fallback_text


def extract_resume_text(path: str | Path) -> tuple[str, str]:
    """Read raw text from `.pdf`, `.docx`, `.txt`, or `.md` without modifying the file."""
    resume_path = Path(path)
    if not resume_path.is_file():
        raise ResumeParseError(f"Resume file not found: {resume_path}")

    suffix = resume_path.suffix.lower()
    if suffix == ".docx":
        return _extract_docx_text(resume_path), "docx"
    if suffix == ".pdf":
        return _extract_pdf_text(resume_path), "pdf"
    if suffix in {".txt", ".md"}:
        # utf-8-sig tolerates a BOM from Windows PowerShell/Notepad saves.
        return resume_path.read_text(encoding="utf-8-sig"), suffix.lstrip(".")
    raise ResumeParseError(f"Unsupported resume format: {suffix}")


def _detect_section_header(line: str) -> str | None:
    cleaned = re.sub(r"[:\-–—_#*]+$", "", line.strip()).strip().lower()
    return _SECTION_ALIASES.get(cleaned)


def _evaluate_fact_ambiguity(category: str, line: str) -> tuple[ConfirmationStatus, str]:
    lower = line.lower()

    if any(tok in lower for tok in ("in progress", "in-progress", "ongoing", "currently building")):
        return (
            ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW,
            "Marked as in-progress; preserve in-progress status unless user confirms completion.",
        )

    if "leetcode" in lower or ("120+" in lower and "problem" in lower):
        return (
            ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW,
            "Problem count only; do not infer difficulty distribution, topic counts, or contest rating.",
        )

    if category == "skills" and not any(
        tok in lower for tok in ("beginner", "intermediate", "advanced", "proficient", "gold")
    ):
        return (
            ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW,
            "Skill proficiency level not stated in resume; confirm level rather than inferring.",
        )

    if category == "education" and "cgpa" not in lower and "gpa" not in lower and "%" not in lower:
        return (
            ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW,
            "Academic grade/CGPA not stated on this line; verify if required for eligibility.",
        )

    return ConfirmationStatus.EXTRACTED_UNCONFIRMED, ""


def parse_resume_text(
    raw_text: str,
    *,
    source_file: str = "uploaded_resume",
    file_format: str = "text",
    default_candidate_name: str = "Shiva Komal",
) -> ParsedResumeResult:
    """Parse extracted resume text into non-PII sections, traceable facts, and ambiguity flags."""
    sections: dict[str, list[str]] = {}
    facts: list[ProfileFactRecord] = []
    ambiguous_facts: list[ProfileFactRecord] = []

    current_section = "header"
    candidate_name = default_candidate_name
    headline = ""
    pii_count = 0

    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue

        cleaned_line, had_pii = _strip_pii_fragments(line)
        if had_pii:
            pii_count += 1
        if not cleaned_line:
            continue

        maybe_section = _detect_section_header(cleaned_line)
        if maybe_section:
            current_section = maybe_section
            sections.setdefault(current_section, [])
            continue

        if current_section == "header":
            if line_no <= 2 and not headline and len(cleaned_line.split()) <= 5 and "|" not in cleaned_line:
                candidate_name = cleaned_line
            elif not headline:
                headline = cleaned_line
            sections.setdefault("header", []).append(cleaned_line)
            continue

        sections.setdefault(current_section, []).append(cleaned_line)

        status, reason = _evaluate_fact_ambiguity(current_section, cleaned_line)
        fact = ProfileFactRecord(
            fact_id=_make_fact_id(current_section, cleaned_line),
            category=current_section,
            text=cleaned_line,
            source_file=Path(source_file).name,
            source_passage=f"section={current_section} line={line_no}: {cleaned_line}",
            confirmation_status=status,
            ambiguity_reason=reason,
        )
        facts.append(fact)
        if status == ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW:
            ambiguous_facts.append(fact)

    return ParsedResumeResult(
        source_file=Path(source_file).name,
        file_format=file_format,
        candidate_name=candidate_name,
        headline=headline,
        sections=sections,
        facts=facts,
        ambiguous_facts=ambiguous_facts,
        pii_lines_detected=pii_count,
    )


def parse_resume_file(
    path: str | Path,
    *,
    default_candidate_name: str = "Shiva Komal",
) -> ParsedResumeResult:
    """Parse a PDF, DOCX, or text master resume file into traceable non-PII facts."""
    resume_path = Path(path)
    raw_text, fmt = extract_resume_text(resume_path)
    return parse_resume_text(
        raw_text,
        source_file=resume_path.name,
        file_format=fmt,
        default_candidate_name=default_candidate_name,
    )
