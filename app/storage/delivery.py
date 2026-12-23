"""Delivery orchestration for Drive uploads and Gmail report notifications (Phase 8).

Drive upload happens before Gmail.  Every artifact is attempted independently, so
one failed upload does not block the report email or other files.  Gmail failure
leaves all local and Drive artifacts intact and records an operational error so the
operator can inspect or resend without losing generated data.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Sequence

from app.database.models import (
    ApplicationStatus,
    DeliveryChannelResult,
    DeliveryFileResult,
    DeliveryResult,
    DeliveryStatus,
    EvolutionArtifacts,
    GeneratedReportArtifacts,
    JobHistory,
    ReportEntry,
    RunRecord,
)
from app.notifications.gmail_client import EmailClient, EmailSendResult
from app.reports.report_builder import render_html_report
from app.resume.generator import sanitize_filename_part
from app.storage.drive_client import DriveClient


def _artifact_path(value: str) -> Path | None:
    if not value:
        return None
    candidate = Path(value)
    return candidate if candidate.is_file() else None


def _upload(
    drive_client: DriveClient,
    *,
    local_path: str | Path,
    folder_id: str,
    result: DeliveryChannelResult,
    remote_name: str = "",
) -> tuple[str, str]:
    """Upload one artifact, record success/failure, and return (id, link)."""
    path = Path(local_path)
    name = remote_name or path.name
    result.attempted += 1
    if not path.is_file():
        result.failed += 1
        result.files.append(
            DeliveryFileResult(
                local_path=str(path),
                remote_name=name,
                status=DeliveryStatus.SKIPPED,
                error="Local artifact not found.",
            )
        )
        return "", ""
    try:
        uploaded = drive_client.upload_file(path, folder_id, name=name)
    except Exception as exc:  # Drive failures must never abort other uploads.
        result.failed += 1
        result.files.append(
            DeliveryFileResult(
                local_path=str(path),
                remote_name=name,
                status=DeliveryStatus.FAILED,
                error=str(exc),
            )
        )
        return "", ""
    result.succeeded += 1
    result.files.append(
        DeliveryFileResult(
            local_path=str(path),
            remote_name=uploaded.name,
            remote_id=uploaded.id,
            web_view_link=uploaded.web_view_link,
            status=DeliveryStatus.SUCCESS,
        )
    )
    return uploaded.id, uploaded.web_view_link


def _finalize_channel(result: DeliveryChannelResult, *, label: str) -> DeliveryChannelResult:
    # Terminal errors (for example a root-folder failure) must stay FAILED even
    # when no per-artifact upload was attempted.
    if result.status == DeliveryStatus.FAILED and not result.failed and not result.succeeded:
        return result
    if result.failed and result.succeeded:
        result.status = DeliveryStatus.PARTIAL
    elif result.failed:
        result.status = DeliveryStatus.FAILED
    elif result.succeeded:
        result.status = DeliveryStatus.SUCCESS
    elif result.status == DeliveryStatus.NOT_ATTEMPTED and result.attempted == 0:
        result.status = DeliveryStatus.SKIPPED
        result.message = result.message or f"{label} had no artifacts to deliver."
    return result


def _build_tracker_csv(history: JobHistory | None, entries: Sequence[ReportEntry]) -> str:
    """Build a private application-tracker snapshot with no candidate PII."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "company",
            "role",
            "location",
            "verification_status",
            "processing_status",
            "application_status",
            "last_reported_at",
            "apply_url",
            "resume_pdf_url",
            "resume_docx_url",
        ]
    )
    if history is not None and history.records:
        for record in sorted(history.records, key=lambda item: (item.company, item.title)):
            writer.writerow(
                [
                    record.company,
                    record.title,
                    record.location,
                    record.verification_status.value,
                    record.processing_status.value,
                    record.application_status.value,
                    record.last_reported_at.isoformat() if record.last_reported_at else "",
                    record.apply_url,
                    record.resume_pdf_url,
                    record.resume_docx_url,
                ]
            )
    else:
        for entry in entries:
            writer.writerow(
                [
                    entry.job.company,
                    entry.job.title,
                    entry.job.location,
                    entry.verification.status.value,
                    "GENERATED",
                    ApplicationStatus.NEW.value,
                    "",
                    entry.job.apply_url,
                    entry.artifact.pdf_path_or_url,
                    entry.artifact.docx_path_or_url,
                ]
            )
    return buffer.getvalue()


def _deliver_drive(
    settings: Any,
    drive_client: DriveClient | None,
    report_artifacts: GeneratedReportArtifacts,
    entries: Sequence[ReportEntry],
    evolution_artifacts: EvolutionArtifacts | None,
    history: JobHistory | None,
    *,
    config_error: str = "",
) -> tuple[DeliveryChannelResult, dict[str, str], dict[str, dict[str, str]], str]:
    result = DeliveryChannelResult(channel="google_drive")
    report_links: dict[str, str] = {}
    resume_links: dict[str, dict[str, str]] = {}
    drive_folder_url = ""

    if drive_client is None:
        if config_error:
            result.failed += 1
            result.status = DeliveryStatus.FAILED
            result.error_category = "delivery_config_error"
            result.message = config_error
            return result, report_links, resume_links, drive_folder_url
        result.status = DeliveryStatus.SKIPPED
        result.message = "Google Drive delivery is disabled or credentials are not configured."
        return result, report_links, resume_links, drive_folder_url

    root_name = str(getattr(settings, "google_drive_root_folder", "Internship-Agent"))
    try:
        root = drive_client.ensure_folder([root_name])
        drive_folder_url = root.web_view_link or drive_client.folder_link(root.id)
    except Exception as exc:
        result.status = DeliveryStatus.FAILED
        result.error_category = "drive_folder_error"
        result.message = f"Could not create/access the Drive root folder: {exc}"
        return result, report_links, resume_links, drive_folder_url

    # Ensure the PRD folder structure even when some artifact types are absent.
    folder_ids: dict[str, str] = {}
    for key, path in {
        "reports": [root_name, "Reports", report_artifacts.weekday],
        "resumes": [root_name, "Tailored-Resumes"],
        "guides": [root_name, "Application-Guides"],
        "tracker": [root_name, "Application-Tracker"],
        "evolution": [root_name, "Resume-Evolution"],
        "master": [root_name, "Master-Resume"],
        "identity": [root_name, "Professional-Identity"],
    }.items():
        try:
            folder_ids[key] = drive_client.ensure_folder(path).id
        except Exception as exc:
            result.failed += 1
            result.files.append(
                DeliveryFileResult(
                    remote_name="/".join(path),
                    status=DeliveryStatus.FAILED,
                    error=str(exc),
                )
            )

    if "reports" in folder_ids:
        for label, path_value in (
            ("HTML report", report_artifacts.html_path),
            ("PDF report", report_artifacts.pdf_path),
        ):
            path = _artifact_path(path_value)
            if path is None:
                continue
            _file_id, link = _upload(
                drive_client,
                local_path=path,
                folder_id=folder_ids["reports"],
                result=result,
            )
            if link:
                report_links[label] = link

    for entry in entries:
        job = entry.job
        job_folder_name = (
            f"{sanitize_filename_part(job.company)}_"
            f"{sanitize_filename_part(job.title)}"
        )
        try:
            job_folder = drive_client.ensure_folder(
                [root_name, "Tailored-Resumes", job_folder_name]
            )
        except Exception as exc:
            result.failed += 1
            result.files.append(
                DeliveryFileResult(
                    remote_name=job_folder_name,
                    status=DeliveryStatus.FAILED,
                    error=str(exc),
                )
            )
            continue

        links: dict[str, str] = {}
        for kind, path_value in (
            ("pdf", entry.artifact.pdf_path_or_url),
            ("docx", entry.artifact.docx_path_or_url),
        ):
            path = _artifact_path(path_value)
            if path is None:
                if path_value.startswith(("http://", "https://")):
                    links[kind] = path_value
                continue
            _file_id, link = _upload(
                drive_client,
                local_path=path,
                folder_id=job_folder.id,
                result=result,
            )
            if link:
                links[kind] = link
        if links:
            resume_links[job.job_id] = links

        guide_path = _artifact_path(entry.guide.guide_path)
        if guide_path and "guides" in folder_ids:
            _file_id, link = _upload(
                drive_client,
                local_path=guide_path,
                folder_id=folder_ids["guides"],
                result=result,
                remote_name=(
                    f"{sanitize_filename_part(job.company)}_"
                    f"{sanitize_filename_part(job.title)}_Application_Guide.md"
                ),
            )
            if link:
                report_links[f"Guide: {job.company}"] = link

    if evolution_artifacts is not None and "evolution" in folder_ids:
        for label, path_value in (
            ("Evolution Markdown", evolution_artifacts.markdown_path),
            ("Evolution JSON", evolution_artifacts.json_path),
        ):
            path = _artifact_path(path_value)
            if path is None:
                continue
            _file_id, link = _upload(
                drive_client,
                local_path=path,
                folder_id=folder_ids["evolution"],
                result=result,
            )
            if link:
                report_links[label] = link

    if "tracker" in folder_ids:
        tracker_text = _build_tracker_csv(history, entries)
        tracker_path = (
            Path(getattr(settings, "generated_output_dir", "generated"))
            / "Application-Tracker"
            / "Application_Tracker.csv"
        )
        try:
            tracker_path.parent.mkdir(parents=True, exist_ok=True)
            tracker_path.write_text(tracker_text, encoding="utf-8")
            _file_id, link = _upload(
                drive_client,
                local_path=tracker_path,
                folder_id=folder_ids["tracker"],
                result=result,
                remote_name="Application_Tracker.csv",
            )
            if link:
                report_links["Application tracker"] = link
        except OSError as exc:
            result.failed += 1
            result.files.append(
                DeliveryFileResult(
                    remote_name="Application_Tracker.csv",
                    status=DeliveryStatus.FAILED,
                    error=f"Could not write tracker snapshot: {exc}",
                )
            )

    result = _finalize_channel(result, label="Google Drive")
    if result.status == DeliveryStatus.PARTIAL:
        result.error_category = "drive_partial_failure"
        result.message = (
            f"Google Drive uploaded {result.succeeded} artifact(s) and failed "
            f"{result.failed}; local artifacts were retained."
        )
    elif result.status == DeliveryStatus.FAILED:
        result.error_category = "drive_failure"
        result.message = "Google Drive upload failed; all artifacts remain available locally."
    elif result.status == DeliveryStatus.SUCCESS:
        result.message = f"Google Drive uploaded {result.succeeded} artifact(s)."
    return result, report_links, resume_links, drive_folder_url


def _build_text_body(
    run_record: RunRecord,
    report_artifacts: GeneratedReportArtifacts,
    entries: Sequence[ReportEntry],
    resume_links: dict[str, dict[str, str]],
    drive_folder_url: str,
) -> str:
    counts = run_record.counts
    lines = [
        f"AI Internship Hunting Report - {report_artifacts.weekday}, {report_artifacts.report_date}",
        f"Run ID: {run_record.run_id}",
        (
            "Counts: "
            f"discovered={counts.get('discovered', 0)}, "
            f"verified={counts.get('verified', 0)}, "
            f"recommended={counts.get('recommended', 0)}, "
            f"history_skipped={counts.get('history_skipped', 0)}"
        ),
    ]
    if drive_folder_url:
        lines.append(f"Private Drive folder: {drive_folder_url}")
    lines.append("")
    if not entries:
        lines.append(
            "No new verified internships passed eligibility in this run. "
            "No opportunities were fabricated."
        )
    for index, entry in enumerate(entries, start=1):
        job = entry.job
        lines.extend(
            [
                f"{index}. {job.company} - {job.title} ({entry.match.score}/100, "
                f"{entry.match.eligibility.value})",
                f"   Location: {job.location} ({job.work_mode})",
                f"   Apply: {entry.guide.direct_apply_url}",
                f"   Deadline: {entry.guide.deadline}",
                f"   Resume PDF: {resume_links.get(job.job_id, {}).get('pdf', 'Not available via Drive (local artifact retained)')}",
                f"   Resume DOCX: {resume_links.get(job.job_id, {}).get('docx', 'Not available via Drive (local artifact retained)')}",
                "",
            ]
        )
    lines.append(
        "Submission policy: manual user approval only. This agent never submits "
        "applications or contacts recruiters."
    )
    return "\n".join(lines)


def _deliver_email(
    settings: Any,
    email_client: EmailClient | None,
    run_record: RunRecord,
    report_artifacts: GeneratedReportArtifacts,
    entries: Sequence[ReportEntry],
    *,
    rejection_reasons: Sequence[str],
    evolution_summary: str,
    resume_links: dict[str, dict[str, str]],
    report_links: dict[str, str],
    drive_folder_url: str,
    skip_email: bool = False,
    config_error: str = "",
) -> DeliveryChannelResult:
    result = DeliveryChannelResult(channel="gmail")
    if email_client is None:
        if config_error:
            result.failed += 1
            result.status = DeliveryStatus.FAILED
            result.error_category = "delivery_config_error"
            result.message = config_error
            return result
        result.status = DeliveryStatus.SKIPPED
        result.message = "Gmail delivery is disabled or credentials are not configured."
        return result

    recipient = str(getattr(settings, "gmail_recipient_email", "") or "").strip()
    if not recipient:
        result.status = DeliveryStatus.SKIPPED
        result.message = "GMAIL_RECIPIENT_EMAIL is not configured."
        return result

    if skip_email:
        result.status = DeliveryStatus.SKIPPED
        result.message = (
            "Gmail report was already delivered for these jobs; skipping duplicate email."
        )
        return result

    html_body = render_html_report(
        run_record,
        list(entries),
        weekday=report_artifacts.weekday,
        rejection_reasons=list(rejection_reasons),
        evolution_summary=evolution_summary,
        resume_link_overrides=resume_links,
        drive_folder_url=drive_folder_url,
        report_links=report_links,
    )
    text_body = _build_text_body(
        run_record, report_artifacts, entries, resume_links, drive_folder_url
    )
    subject = (
        f"Internship Report - {report_artifacts.weekday}, {report_artifacts.report_date} "
        f"({len(entries)} qualified role{'s' if len(entries) != 1 else ''})"
    )
    attachments: list[Path] = []
    pdf_path = _artifact_path(report_artifacts.pdf_path)
    if pdf_path is not None:
        attachments.append(pdf_path)

    try:
        send_result: EmailSendResult = email_client.send_html(
            recipient=recipient,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            attachments=attachments,
        )
    except Exception as exc:
        send_result = EmailSendResult(
            status=DeliveryStatus.FAILED,
            recipient=recipient,
            subject=subject,
            error=str(exc),
            attachment_count=len(attachments),
        )

    result.attempted = 1
    result.files.append(
        DeliveryFileResult(
            remote_name="email",
            status=send_result.status,
            remote_id=send_result.message_id,
            error=send_result.error,
        )
    )
    if send_result.status == DeliveryStatus.SUCCESS:
        result.succeeded = 1
        result.status = DeliveryStatus.SUCCESS
        result.message = "Gmail report delivered."
    elif send_result.status == DeliveryStatus.SKIPPED:
        result.status = DeliveryStatus.SKIPPED
        result.message = send_result.error or "Gmail delivery skipped."
    else:
        result.failed = 1
        result.status = DeliveryStatus.FAILED
        result.error_category = "gmail_failure"
        result.message = (
            send_result.error
            or "Gmail delivery failed; report and resume artifacts were retained."
        )
    return result


def summarize_delivery_status(result: DeliveryResult) -> str:
    """Return a compact run-level delivery state for RunRecord/history."""
    statuses = {result.drive.status, result.gmail.status}
    if statuses <= {DeliveryStatus.SKIPPED, DeliveryStatus.NOT_ATTEMPTED}:
        return "skipped"
    if DeliveryStatus.FAILED in statuses and DeliveryStatus.SUCCESS not in statuses:
        return "failed"
    if DeliveryStatus.PARTIAL in statuses or DeliveryStatus.FAILED in statuses:
        return "partial"
    if DeliveryStatus.SUCCESS in statuses:
        return "success"
    return "not_attempted"


def delivery_failure_details(result: DeliveryResult) -> list[tuple[str, str]]:
    """Collect safe (category, message) failure entries for run errors/history."""
    details: list[tuple[str, str]] = []
    for channel in (result.drive, result.gmail):
        if channel.status in {DeliveryStatus.FAILED, DeliveryStatus.PARTIAL}:
            category = (
                "delivery_config_error"
                if channel.error_category == "delivery_config_error"
                else "delivery_error"
            )
            if channel.message:
                details.append((category, f"{channel.channel}: {channel.message}"))
            for file_result in channel.files:
                if file_result.status == DeliveryStatus.FAILED and file_result.error:
                    details.append(
                        (
                            category,
                            f"{channel.channel}/{file_result.remote_name}: "
                            f"{file_result.error}",
                        )
                    )
    return details


def delivery_failure_messages(result: DeliveryResult) -> list[str]:
    """Collect safe failure strings for durable history/run errors."""
    return [message for _category, message in delivery_failure_details(result)]


def deliver_run_artifacts(
    settings: Any,
    *,
    run_record: RunRecord,
    report_artifacts: GeneratedReportArtifacts,
    entries: Sequence[ReportEntry],
    evolution_artifacts: EvolutionArtifacts | None = None,
    drive_client: DriveClient | None = None,
    email_client: EmailClient | None = None,
    rejection_reasons: Sequence[str] = (),
    evolution_summary: str = "",
    history: JobHistory | None = None,
    skip_email: bool = False,
    drive_config_error: str = "",
    gmail_config_error: str = "",
) -> DeliveryResult:
    """Upload reports/resumes to Drive and email the report, isolating failures."""
    drive_result, report_links, resume_links, drive_folder_url = _deliver_drive(
        settings,
        drive_client,
        report_artifacts,
        entries,
        evolution_artifacts,
        history,
        config_error=drive_config_error,
    )
    gmail_result = _deliver_email(
        settings,
        email_client,
        run_record,
        report_artifacts,
        entries,
        rejection_reasons=rejection_reasons,
        evolution_summary=evolution_summary,
        resume_links=resume_links,
        report_links=report_links,
        drive_folder_url=drive_folder_url,
        skip_email=skip_email,
        config_error=gmail_config_error,
    )
    notes: list[str] = []
    if drive_result.status in {DeliveryStatus.FAILED, DeliveryStatus.PARTIAL}:
        notes.append(
            "Drive delivery was incomplete; local report/resume artifacts were retained."
        )
    if gmail_result.status == DeliveryStatus.FAILED:
        notes.append(
            "Gmail delivery failed; local and Drive artifacts were retained for retry."
        )
    return DeliveryResult(
        run_id=run_record.run_id,
        drive=drive_result,
        gmail=gmail_result,
        report_links=report_links,
        resume_links=resume_links,
        drive_folder_url=drive_folder_url,
        notes=notes,
    )
