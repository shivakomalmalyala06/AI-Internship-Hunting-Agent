"""HTML and PDF internship report generation including partial and no-match runs (PRD Section 10)."""

from __future__ import annotations

import html
from pathlib import Path

from app.database.models import (
    GeneratedReportArtifacts,
    ReportEntry,
    RunRecord,
)
from app.utils.pdf_writer import write_structured_pdf


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _format_stipend(entry: ReportEntry) -> str:
    stipend = entry.job.stipend_text or "Not stated"
    if entry.job.is_paid is False and "unpaid" not in stipend.lower():
        return f"Unpaid ({stipend})"
    return stipend


def _build_run_status_notes(
    run_record: RunRecord,
    entries: list[ReportEntry],
    rejection_reasons: list[str] | None = None,
) -> tuple[bool, bool, list[str]]:
    count = len(entries)
    is_no_match = count == 0
    is_partial = 0 < count < 3
    history_skipped = int(run_record.counts.get("history_skipped", 0))
    notes: list[str] = []

    if is_no_match:
        if history_skipped:
            notes.append(
                "No New Internships: 0 new verified open internships passed eligibility criteria "
                f"in this run; {history_skipped} previously reported job(s) were skipped to prevent "
                "duplicate delivery."
            )
        else:
            notes.append(
                "No-Match Report: 0 verified open internships passed eligibility criteria in this run. "
                "No opportunities were fabricated to meet a target."
            )
        counts = run_record.counts
        notes.append(
            "Search summary: "
            f"discovered={counts.get('discovered', 0)}, "
            f"deduplicated={counts.get('deduplicated', 0)}, "
            f"verified_open={counts.get('verified', 0)}, "
            f"rejected_or_closed={counts.get('rejected', 0)}, "
            f"history_skipped={history_skipped}."
        )
        if rejection_reasons:
            notes.append(f"Primary reasons: {'; '.join(rejection_reasons[:8])}")
    elif is_partial:
        notes.append(
            f"Partial Run Notice: Only {count} verified internship(s) passed quality and eligibility "
            "thresholds (below the 3-4 target). Unqualified jobs were excluded."
        )
        if history_skipped:
            notes.append(
                f"{history_skipped} previously reported job(s) were skipped to prevent duplicate delivery."
            )
    else:
        notes.append(
            f"Verified Shortlist: {count} qualified internship(s) met verification and eligibility criteria."
        )
        if history_skipped:
            notes.append(
                f"{history_skipped} previously reported job(s) were skipped to prevent duplicate delivery."
            )

    return is_partial, is_no_match, notes


def render_html_report(
    run_record: RunRecord,
    entries: list[ReportEntry],
    *,
    weekday: str,
    rejection_reasons: list[str] | None = None,
    evolution_summary: str = "",
    resume_link_overrides: dict[str, dict[str, str]] | None = None,
    drive_folder_url: str = "",
    report_links: dict[str, str] | None = None,
) -> str:
    """Render a clean, self-contained HTML email report covering all PRD Section 10.2 fields."""
    is_partial, is_no_match, status_notes = _build_run_status_notes(
        run_record, entries, rejection_reasons
    )
    report_date = run_record.started_at.strftime("%Y-%m-%d")
    counts = run_record.counts

    banner_bg = "#fef3c7" if (is_partial or is_no_match) else "#ecfdf5"
    banner_border = "#d97706" if (is_partial or is_no_match) else "#059669"

    parts: list[str] = [
        "<!DOCTYPE html>",
        "<html lang='en'><head><meta charset='utf-8'>",
        f"<title>Internship Report - {_esc(report_date)} ({_esc(weekday)})</title>",
        "<style>",
        "body{font-family:Segoe UI,Arial,sans-serif;color:#1f2937;line-height:1.5;max-width:860px;margin:24px auto;padding:0 16px;}",
        "h1{color:#0f172a;margin-bottom:4px;} h2{color:#1e3a8a;border-bottom:1px solid #e5e7eb;padding-bottom:4px;}",
        ".meta{color:#4b5563;font-size:14px;margin-bottom:16px;}",
        f".banner{{background:{banner_bg};border-left:4px solid {banner_border};padding:12px 16px;margin:16px 0;border-radius:4px;}}",
        ".card{border:1px solid #d1d5db;border-radius:8px;padding:16px;margin:18px 0;background:#ffffff;}",
        ".score{font-weight:700;color:#1d4ed8;} ul{margin:6px 0 12px 20px;}",
        "table{border-collapse:collapse;width:100%;margin:8px 0;} td{padding:4px 8px;border-bottom:1px solid #f3f4f6;vertical-align:top;}",
        "td.k{font-weight:600;width:220px;color:#374151;}",
        "</style></head><body>",
        f"<h1>AI Internship Hunting Report &mdash; {_esc(weekday)}, {_esc(report_date)}</h1>",
        f"<div class='meta'>Run ID: <code>{_esc(run_record.run_id)}</code> | "
        f"Quota Status: <strong>{_esc(run_record.quota_status)}</strong> | "
        f"Discovered: {counts.get('discovered', 0)} | Deduplicated: {counts.get('deduplicated', 0)} | "
        f"Verified Open: {counts.get('verified', 0)} | Rejected/Closed/Unverified: {counts.get('rejected', 0)} | "
        f"Recommended: {len(entries)}</div>",
        "<div class='banner'>",
    ]
    for note in status_notes:
        parts.append(f"<div>{_esc(note)}</div>")
    parts.append("</div>")

    if drive_folder_url:
        parts.append(
            "<div class='banner'>Private Google Drive folder: "
            f"<a href='{_esc(drive_folder_url)}'>{_esc(drive_folder_url)}</a></div>"
        )
    if report_links:
        links = " | ".join(
            f"<a href='{_esc(url)}'>{_esc(label)}</a>"
            for label, url in report_links.items()
            if url
        )
        if links:
            parts.append(f"<div class='meta'>Report files: {links}</div>")

    if not entries:
        parts.append("<h2>No Qualified Internships Found</h2>")
        parts.append(
            "<p>No listings passed official verification and eligibility filters during this run. "
            "Check rejection reasons above or adjust target filters if appropriate.</p>"
        )
    else:
        for idx, entry in enumerate(entries, start=1):
            job = entry.job
            ver = entry.verification
            ana = entry.analysis
            match = entry.match
            art = entry.artifact
            guide = entry.guide

            req_skills = ", ".join(ana.required_skills) if ana.required_skills else "Not specified"
            pref_skills = ", ".join(ana.preferred_skills) if ana.preferred_skills else "Not specified"
            matched_str = ", ".join(match.matched_skills) if match.matched_skills else "None"
            gaps_str = ", ".join(match.gaps) if match.gaps else "None"
            unc_list = list(dict.fromkeys([*match.uncertainties, *guide.uncertainties]))
            unc_str = "; ".join(unc_list) if unc_list else "None"

            parts.append("<div class='card'>")
            parts.append(
                f"<h2>{idx}. {_esc(job.company)} &mdash; {_esc(job.title)} "
                f"<span class='score'>({match.score}/100 | {_esc(match.eligibility.value)})</span></h2>"
            )
            parts.append("<table>")
            parts.append(
                f"<tr><td class='k'>Location &amp; Work Mode</td><td>{_esc(job.location)} ({_esc(job.work_mode)})</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Duration &amp; Stipend</td><td>{_esc(job.duration_text)} | {_esc(_format_stipend(entry))}</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Official Employer Page</td><td><a href='{_esc(guide.official_employer_url)}'>{_esc(guide.official_employer_url)}</a></td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Direct Application Link</td><td><a href='{_esc(guide.direct_apply_url)}'>{_esc(guide.direct_apply_url)}</a></td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Verification</td><td>{_esc(ver.status.value)} (checked {_esc(ver.checked_at.isoformat())})</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Eligibility &amp; Requirements</td><td>{_esc(match.eligibility.value)} &mdash; "
                f"Education: {_esc(ana.education_requirements)}; Batch: {_esc(ana.graduation_year_requirement)}; "
                f"Min CGPA: {_esc(ana.min_cgpa if ana.min_cgpa is not None else 'Not stated')}<br>"
                f"Required: {_esc(req_skills)}<br>Preferred: {_esc(pref_skills)}</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Fit Explanation</td><td>{_esc(match.explanation)}</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Matched / Missing / Uncertainties</td><td>"
                f"<strong>Matched:</strong> {_esc(matched_str)}<br>"
                f"<strong>Missing:</strong> {_esc(gaps_str)}<br>"
                f"<strong>Uncertainties:</strong> {_esc(unc_str)}</td></tr>"
            )
            parts.append(
                f"<tr><td class='k'>Application Deadline</td><td>{_esc(guide.deadline)}</td></tr>"
            )
            resume_override = (resume_link_overrides or {}).get(job.job_id, {})
            pdf_value = resume_override.get("pdf") or art.pdf_path_or_url or "Not generated"
            docx_value = resume_override.get("docx") or art.docx_path_or_url or "Not generated"
            pdf_html = (
                f"<a href='{_esc(pdf_value)}'>{_esc(pdf_value)}</a>"
                if resume_override.get("pdf")
                else f"<code>{_esc(pdf_value)}</code>"
            )
            docx_html = (
                f"<a href='{_esc(docx_value)}'>{_esc(docx_value)}</a>"
                if resume_override.get("docx")
                else f"<code>{_esc(docx_value)}</code>"
            )
            parts.append(
                f"<tr><td class='k'>Tailored Resumes</td><td>"
                f"PDF: {pdf_html}<br>"
                f"DOCX: {docx_html}</td></tr>"
            )
            if entry.evolution_note:
                parts.append(
                    f"<tr><td class='k'>Resume Evolution Note</td><td>{_esc(entry.evolution_note)}</td></tr>"
                )
            parts.append("</table>")

            parts.append("<div><strong>Required Documents:</strong><ul>")
            for doc in guide.documents_required:
                parts.append(f"<li>{_esc(doc)}</li>")
            parts.append("</ul><strong>Application Instructions (Manual Only):</strong><ol>")
            for step in guide.ordered_steps:
                parts.append(f"<li>{_esc(step)}</li>")
            parts.append("</ol></div></div>")

    if evolution_summary:
        parts.append("<h2>Resume Evolution Snapshot</h2>")
        parts.append(f"<p>{_esc(evolution_summary)}</p>")

    parts.append(
        "<p class='meta'>Submission policy: Manual user approval only. "
        "This agent never submits internship applications or contacts recruiters automatically.</p>"
    )
    parts.append("</body></html>")
    return "\n".join(parts)


def _build_pdf_report_blocks(
    run_record: RunRecord,
    entries: list[ReportEntry],
    *,
    weekday: str,
    status_notes: list[str],
    evolution_summary: str,
) -> list[tuple[str, str]]:
    report_date = run_record.started_at.strftime("%Y-%m-%d")
    counts = run_record.counts
    blocks: list[tuple[str, str]] = [
        ("title", f"AI Internship Hunting Report - {weekday}, {report_date}"),
        (
            "body",
            f"Run ID: {run_record.run_id} | Quota: {run_record.quota_status} | "
            f"Discovered: {counts.get('discovered', 0)} | Deduplicated: {counts.get('deduplicated', 0)} | "
            f"Verified: {counts.get('verified', 0)} | Rejected: {counts.get('rejected', 0)} | "
            f"Recommended: {len(entries)}",
        ),
        ("heading", "RUN SUMMARY"),
    ]
    for note in status_notes:
        blocks.append(("bullet", note))

    if not entries:
        blocks.append(("heading", "NO MATCH DETAILS"))
        blocks.append(
            (
                "body",
                "0 verified open internships passed eligibility criteria. No opportunities fabricated.",
            )
        )
    else:
        for idx, entry in enumerate(entries, start=1):
            job = entry.job
            ver = entry.verification
            ana = entry.analysis
            match = entry.match
            art = entry.artifact
            guide = entry.guide

            blocks.append(
                (
                    "heading",
                    f"{idx}. {job.company} - {job.title} ({match.score}/100 | {match.eligibility.value})",
                )
            )
            blocks.append(("bullet", f"Location/Mode: {job.location} ({job.work_mode})"))
            blocks.append(("bullet", f"Duration/Stipend: {job.duration_text} | {_format_stipend(entry)}"))
            blocks.append(("bullet", f"Employer URL: {guide.official_employer_url}"))
            blocks.append(("bullet", f"Direct Apply URL: {guide.direct_apply_url}"))
            blocks.append(("bullet", f"Verification: {ver.status.value} at {ver.checked_at.isoformat()}"))
            blocks.append(
                (
                    "bullet",
                    f"Requirements: Edu={ana.education_requirements}; Batch={ana.graduation_year_requirement}; "
                    f"Required={', '.join(ana.required_skills) or 'Not specified'}",
                )
            )
            blocks.append(("bullet", f"Fit Explanation: {match.explanation}"))
            blocks.append(
                (
                    "bullet",
                    f"Matched: {', '.join(match.matched_skills) or 'None'} | "
                    f"Missing: {', '.join(match.gaps) or 'None'}",
                )
            )
            blocks.append(("bullet", f"Deadline: {guide.deadline}"))
            blocks.append(
                (
                    "bullet",
                    f"Resumes: PDF={art.pdf_path_or_url or 'N/A'} | DOCX={art.docx_path_or_url or 'N/A'}",
                )
            )
            blocks.append(
                ("bullet", f"Manual Steps: {' '.join(f'{i}. {s}' for i, s in enumerate(guide.ordered_steps, 1))}")
            )
            if entry.evolution_note:
                blocks.append(("bullet", f"Resume Evolution Note: {entry.evolution_note}"))

    if evolution_summary:
        blocks.append(("heading", "RESUME EVOLUTION SNAPSHOT"))
        blocks.append(("body", evolution_summary))

    return blocks


def generate_report_artifacts(
    run_record: RunRecord,
    entries: list[ReportEntry],
    output_dir: str | Path,
    *,
    weekday: str | None = None,
    rejection_reasons: list[str] | None = None,
    evolution_summary: str = "",
    resume_link_overrides: dict[str, dict[str, str]] | None = None,
    drive_folder_url: str = "",
    report_links: dict[str, str] | None = None,
) -> GeneratedReportArtifacts:
    """Generate and persist HTML and PDF internship reports under Reports/<Weekday>/."""
    active_weekday = weekday or run_record.started_at.strftime("%A")
    report_date = run_record.started_at.strftime("%Y-%m-%d")
    is_partial, is_no_match, status_notes = _build_run_status_notes(
        run_record, entries, rejection_reasons
    )

    reports_dir = Path(output_dir) / "Reports" / active_weekday
    reports_dir.mkdir(parents=True, exist_ok=True)

    html_path = reports_dir / f"Internship_Report_{run_record.run_id}.html"
    pdf_path = reports_dir / f"Internship_Report_{run_record.run_id}.pdf"

    html_content = render_html_report(
        run_record,
        entries,
        weekday=active_weekday,
        rejection_reasons=rejection_reasons,
        evolution_summary=evolution_summary,
        resume_link_overrides=resume_link_overrides,
        drive_folder_url=drive_folder_url,
        report_links=report_links,
    )
    html_path.write_text(html_content, encoding="utf-8")

    pdf_blocks = _build_pdf_report_blocks(
        run_record,
        entries,
        weekday=active_weekday,
        status_notes=status_notes,
        evolution_summary=evolution_summary,
    )
    write_structured_pdf(
        pdf_blocks,
        pdf_path,
        title=f"Internship Report {report_date}",
        subject=f"run_id={run_record.run_id}; weekday={active_weekday}; count={len(entries)}",
    )

    return GeneratedReportArtifacts(
        run_id=run_record.run_id,
        report_date=report_date,
        weekday=active_weekday,
        recommended_count=len(entries),
        is_partial_run=is_partial,
        is_no_match_run=is_no_match,
        html_path=str(html_path),
        pdf_path=str(pdf_path),
        html_content=html_content,
        summary_notes=status_notes,
    )
