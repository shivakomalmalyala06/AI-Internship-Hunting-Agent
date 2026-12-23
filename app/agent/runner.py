"""Agent runner and orchestration logic for the AI Internship Hunting Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.application.guide import build_application_guide, write_application_guide_markdown
from app.config.settings import Settings
from app.database.history import (
    JobHistoryRepository,
    JobHistoryService,
    NullHistoryBackend,
    build_history_repository,
    find_history_record,
)
from app.database.models import (
    CandidateProfile,
    DeliveryStatus,
    EvolutionArtifacts,
    Job,
    JobAnalysisResult,
    JobMatch,
    JobVerification,
    ReportEntry,
    ResumeArtifact,
    RunRecord,
)
from app.discovery.base import DiscoveryClient, DiscoveryQuotaError
from app.discovery.firecrawl_client import (
    DiscoveryAuthError,
    DiscoveryEndpointRetiredError,
    DiscoveryError,
    FirecrawlClient,
)
from app.discovery.mock_firecrawl import DEFAULT_SAMPLE_JOBS_PATH, MockFirecrawlClient
from app.discovery.normalizer import compute_job_fingerprint, normalize_and_deduplicate
from app.discovery.queries import build_discovery_queries
from app.discovery.verifier import verify_jobs
from app.evolution.demand import build_job_skill_demand
from app.evolution.gaps import build_job_evolution_note
from app.evolution.progress import load_learning_progress
from app.evolution.report import (
    build_resume_evolution_report,
    load_latest_evolution_report,
    write_evolution_report,
)
from app.intelligence.base import (
    IntelligenceAuthError,
    IntelligenceError,
    IntelligenceQuotaError,
    LLMClient,
)
from app.intelligence.gemini_client import GeminiClient
from app.intelligence.mock_gemini import MockGeminiClient
from app.matching.filters import filter_jobs
from app.matching.scorer import rank_matches, score_job_match
from app.notifications.gmail_client import EmailClient, GmailError, build_email_client
from app.reports.report_builder import generate_report_artifacts
from app.resume.generator import generate_resume_pair
from app.resume.profile_store import (
    DEFAULT_PRIVATE_PROFILE_PATH,
    CanonicalProfileBundle,
    build_profile_bundle_from_baseline,
    load_profile_bundle,
)
from app.resume.strategy import build_resume_plan
from app.resume.validator import validate_generated_resume_pair
from app.storage.delivery import (
    deliver_run_artifacts,
    delivery_failure_details,
    delivery_failure_messages,
    summarize_delivery_status,
)
from app.storage.drive_client import DriveClient, build_drive_client
from app.storage.google_auth import (
    DEFAULT_GOOGLE_SCOPES,
    DRIVE_FILE_SCOPE,
    GMAIL_SEND_SCOPE,
    GoogleCredentialError,
    load_google_credentials,
)
from app.utils.logging import (
    get_logger,
    log_stage,
    redact_pii_text,
    setup_logging,
)
from app.utils.run_context import RunContext


def load_active_profile_bundle(
    profile_path: Path = DEFAULT_PRIVATE_PROFILE_PATH,
) -> CanonicalProfileBundle:
    """Load saved private canonical profile bundle if present, else baseline bundle."""
    if profile_path.is_file():
        return load_profile_bundle(profile_path)
    return build_profile_bundle_from_baseline()


def load_active_candidate_profile(
    profile_path: Path = DEFAULT_PRIVATE_PROFILE_PATH,
) -> CandidateProfile:
    """Load saved private canonical profile if present, else baseline profile."""
    return load_active_profile_bundle(profile_path).profile


def build_job_fingerprint(company: str, title: str, location: str) -> str:
    """Create a deterministic normalized fingerprint for deduplication."""
    return compute_job_fingerprint(company=company, title=title, location=location)


def _build_delivery_clients(
    settings: Settings,
    drive_client: DriveClient | None,
    email_client: EmailClient | None,
) -> tuple[DriveClient | None, EmailClient | None, str, str]:
    """Resolve delivery clients and collect exact, safe configuration errors.

    In live mode, credentials are loaded once and shared by the clients built
    for this run.  A still-valid access token is reused without refresh; only an
    expired or missing access token triggers a refresh.
    """
    active_drive = drive_client
    active_email = email_client
    drive_config_error = ""
    email_config_error = ""

    if settings.mock_mode or not settings.delivery_enabled:
        if active_drive is None:
            try:
                active_drive = build_drive_client(settings)
            except GoogleCredentialError as exc:
                drive_config_error = str(exc)
            except Exception:
                drive_config_error = (
                    "Google Drive delivery client could not be configured safely."
                )
        if active_email is None:
            try:
                active_email = build_email_client(settings)
            except (GoogleCredentialError, GmailError) as exc:
                email_config_error = str(exc)
            except Exception:
                email_config_error = (
                    "Gmail delivery client could not be configured safely."
                )
        return active_drive, active_email, drive_config_error, email_config_error

    need_drive = active_drive is None
    need_email = active_email is None
    shared_credentials: Any | None = None
    credential_error = ""
    if need_drive or need_email:
        if need_drive and need_email:
            scopes = DEFAULT_GOOGLE_SCOPES
        elif need_drive:
            scopes = (DRIVE_FILE_SCOPE,)
        else:
            scopes = (GMAIL_SEND_SCOPE,)
        try:
            shared_credentials = load_google_credentials(settings, scopes)
        except GoogleCredentialError as exc:
            credential_error = str(exc)
        except Exception:
            credential_error = (
                "Google OAuth credentials could not be loaded safely."
            )

    if need_drive:
        if credential_error:
            drive_config_error = credential_error
        else:
            try:
                active_drive = build_drive_client(
                    settings, credentials=shared_credentials
                )
            except GoogleCredentialError as exc:
                drive_config_error = str(exc)
            except Exception:
                drive_config_error = (
                    "Google Drive delivery client could not be configured safely."
                )
            if active_drive is None and not drive_config_error:
                drive_config_error = "Google Drive delivery is not configured."

    if need_email:
        if credential_error:
            email_config_error = credential_error
        else:
            try:
                active_email = build_email_client(
                    settings, credentials=shared_credentials
                )
            except (GoogleCredentialError, GmailError) as exc:
                email_config_error = str(exc)
            except Exception:
                email_config_error = (
                    "Gmail delivery client could not be configured safely."
                )
            if active_email is None and not email_config_error:
                email_config_error = "Gmail delivery is not configured."

    return active_drive, active_email, drive_config_error, email_config_error


def run_agent(
    settings: Settings,
    *,
    sample_jobs_path: Path | None = None,
    discovery_client: DiscoveryClient | None = None,
    llm_client: LLMClient | None = None,
    history_repository: JobHistoryRepository | None = None,
    drive_client: DriveClient | None = None,
    email_client: EmailClient | None = None,
) -> RunRecord:
    """Execute discovery, verification, matching, resumes, guides, reports, and delivery."""
    redaction_terms = tuple(settings.get_redaction_terms())
    ctx = RunContext(mode="mock" if settings.mock_mode else "live", redaction_terms=redaction_terms)
    setup_logging(
        level=settings.log_level,
        log_format=settings.log_format,
        run_id=ctx.run_id,
        secrets=redaction_terms,
    )
    logger = get_logger("agent.runner")

    log_stage(logger, "startup", "started", config=settings.safe_summary())
    settings.validate_required_secrets()

    try:
        active_history_repo = history_repository or build_history_repository(settings)
    except Exception as exc:
        ctx.record_error(
            stage="job_history", category="history_config_error", message=str(exc)
        )
        active_history_repo = JobHistoryRepository(NullHistoryBackend())
    history_service = JobHistoryService(
        active_history_repo,
        dedupe_days=settings.job_history_dedupe_days,
        retention_days=settings.job_history_retention_days,
        redaction_terms=redaction_terms,
    )
    history = None
    if history_service.enabled:
        try:
            history = history_service.load()
            log_stage(
                logger,
                "job_history",
                "started",
                backend=history_service.describe(),
                records=len(history.records),
                runs=len(history.runs),
            )
        except Exception as exc:
            ctx.record_error(
                stage="job_history", category="history_load_error", message=str(exc)
            )
            log_stage(
                logger,
                "job_history",
                "failed",
                error_category="history_load_error",
                message=str(exc),
            )
            history_service = JobHistoryService(
                JobHistoryRepository(NullHistoryBackend()),
                dedupe_days=settings.job_history_dedupe_days,
                retention_days=settings.job_history_retention_days,
                redaction_terms=redaction_terms,
            )

    if discovery_client is not None:
        active_discovery: DiscoveryClient = discovery_client
    elif settings.mock_mode:
        active_discovery = MockFirecrawlClient(
            sample_jobs_path=sample_jobs_path or DEFAULT_SAMPLE_JOBS_PATH,
            max_calls=settings.max_firecrawl_calls_per_run,
        )
    else:
        assert settings.firecrawl_api_key is not None
        active_discovery = FirecrawlClient(
            api_key=settings.firecrawl_api_key,
            max_calls=settings.max_firecrawl_calls_per_run,
        )

    if llm_client is not None:
        active_llm: LLMClient = llm_client
    elif settings.mock_mode:
        active_llm = MockGeminiClient(
            max_calls=settings.max_gemini_calls_per_run,
        )
    else:
        assert settings.gemini_api_key is not None
        active_llm = GeminiClient(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            max_calls=settings.max_gemini_calls_per_run,
        )

    profile_bundle = load_active_profile_bundle()
    profile = profile_bundle.profile
    log_stage(
        logger,
        "profile_load",
        "completed",
        profile_id=profile.profile_id,
        skill_count=len(profile.skills),
    )

    report_entries: list[ReportEntry] = []
    rejection_reasons: list[str] = []
    evolution_summary: str = ""
    evolution_artifacts: EvolutionArtifacts | None = None

    try:
        planned_queries = build_discovery_queries(settings)
        log_stage(logger, "discovery", "started", planned_queries=len(planned_queries))
        raw_leads = active_discovery.search_internships(
            roles=settings.target_roles,
            locations=settings.preferred_locations,
            limit=max(settings.jobs_per_report * 3, 10),
        )
        ctx.discovered_count = len(raw_leads)
        ctx.firecrawl_calls_used = active_discovery.calls_used
        log_stage(logger, "discovery", "completed", discovered=ctx.discovered_count)

        dedup_result = normalize_and_deduplicate(raw_leads)
        ctx.deduplicated_count = len(dedup_result.jobs)
        log_stage(
            logger,
            "deduplication",
            "completed",
            unique_jobs=ctx.deduplicated_count,
            merged_duplicates=len(dedup_result.duplicate_records),
        )

        # Phase 8: persist discovery state before verification spends quota.
        if history_service.enabled:
            try:
                history = history_service.record_discovery(dedup_result.jobs, ctx.run_id)
            except Exception as exc:
                ctx.record_error(
                    stage="job_history",
                    category="history_write_error",
                    message=str(exc),
                )
                log_stage(
                    logger,
                    "job_history",
                    "failed",
                    error_category="history_write_error",
                    message=str(exc),
                )

        verification_batch = verify_jobs(dedup_result.jobs, active_discovery)
        ctx.firecrawl_calls_used = active_discovery.calls_used
        ctx.verified_count = len(verification_batch.verified_open)
        ctx.rejected_count = (
            len(verification_batch.closed)
            + len(verification_batch.unverified)
            + len(verification_batch.rejected)
        )
        verifications_by_id: dict[str, JobVerification] = {
            v.job_id: v for v in verification_batch.verifications
        }
        for ver in verification_batch.verifications:
            if ver.job_id not in {j.job_id for j in verification_batch.verified_open}:
                rejection_reasons.append(f"{ver.status.value}: {ver.reason}")

        log_stage(
            logger,
            "verification",
            "completed",
            verified_open=ctx.verified_count,
            closed=len(verification_batch.closed),
            unverified=len(verification_batch.unverified),
            rejected=len(verification_batch.rejected),
        )

        # Phase 8: record verification outcomes and suppress already-delivered jobs.
        verified_open_for_filter = list(verification_batch.verified_open)
        if history_service.enabled:
            try:
                history = history_service.record_verifications(
                    dedup_result.jobs,
                    verification_batch.verifications,
                    ctx.run_id,
                )
                if history is not None:
                    verified_open_for_filter, history_skipped = (
                        history_service.filter_new_verified_jobs(
                            verified_open_for_filter, history
                        )
                    )
                    ctx.history_skipped_count = len(history_skipped)
                    log_stage(
                        logger,
                        "job_history",
                        "completed",
                        backend=history_service.describe(),
                        new_verified=len(verified_open_for_filter),
                        history_skipped=ctx.history_skipped_count,
                    )
            except Exception as exc:
                ctx.record_error(
                    stage="job_history",
                    category="history_read_error",
                    message=str(exc),
                )
                log_stage(
                    logger,
                    "job_history",
                    "failed",
                    error_category="history_read_error",
                    message=str(exc),
                )

        shortlisted_jobs, filter_decisions = filter_jobs(
            verified_open_for_filter, settings, profile
        )
        decision_by_id = {d.job_id: d for d in filter_decisions}
        pre_filter_rejected = len(verified_open_for_filter) - len(shortlisted_jobs)
        ctx.rejected_count += pre_filter_rejected
        for decision in filter_decisions:
            if not decision.passed:
                rejection_reasons.extend(decision.reasons)

        log_stage(
            logger,
            "filtering",
            "completed",
            shortlisted=len(shortlisted_jobs),
            rejected_by_rules=pre_filter_rejected,
        )

        jobs_by_id: dict[str, Job] = {job.job_id: job for job in shortlisted_jobs}
        analyses_by_id: dict[str, JobAnalysisResult] = {}
        all_matches: list[JobMatch] = []

        for job in shortlisted_jobs:
            analysis = active_llm.analyze_job(job, profile)
            ctx.gemini_calls_used = active_llm.calls_used
            analyses_by_id[job.job_id] = analysis
            match = score_job_match(
                job,
                analysis,
                profile,
                settings,
                filter_decision=decision_by_id.get(job.job_id),
            )
            all_matches.append(match)
            if not match.is_recommended:
                ctx.rejected_count += 1
                rejection_reasons.extend(match.hard_eligibility_failures)

        recommended_matches = rank_matches(all_matches, limit=settings.jobs_per_report)
        ctx.recommended_count = len(recommended_matches)

        log_stage(
            logger,
            "matching",
            "completed",
            analyzed=len(all_matches),
            recommended=ctx.recommended_count,
            top_scores=[m.score for m in recommended_matches],
            gemini_calls=ctx.gemini_calls_used,
        )

        if history_service.enabled and recommended_matches:
            try:
                history_service.record_recommended(
                    [jobs_by_id[match.job_id] for match in recommended_matches]
                )
            except Exception as exc:
                ctx.record_error(
                    stage="job_history",
                    category="history_write_error",
                    message=str(exc),
                )

        # Phase 7: Aggregate verified job demand into a Resume Evolution snapshot.
        matches_by_id = {match.job_id: match for match in all_matches}
        evolution_report = None
        evolution_summary = ""
        try:
            demand_records = [
                build_job_skill_demand(
                    jobs_by_id[job_id],
                    analyses_by_id[job_id],
                    matches_by_id.get(job_id),
                )
                for job_id in analyses_by_id
            ]
            if demand_records:
                progress_records = load_learning_progress(settings.learning_progress_path)
                evolution_window_end = max(
                    ctx.started_at,
                    *(record.analyzed_at for record in demand_records),
                )
                evolution_report = build_resume_evolution_report(
                    demand_records,
                    profile,
                    settings,
                    window_end=evolution_window_end,
                    progress=progress_records,
                    report_id=ctx.run_id,
                    weekly_summary=ctx.started_at.strftime("%A") == "Friday",
                    previous_report=load_latest_evolution_report(
                        settings.generated_output_dir
                    ),
                )
                evolution_artifacts = write_evolution_report(
                    evolution_report,
                    settings.generated_output_dir,
                    run_id=ctx.run_id,
                )
                evolution_summary = evolution_report.snapshot
                ctx.evolution_trend_count = len(evolution_report.trends)
                ctx.evolution_gap_count = len(evolution_report.gaps)
                log_stage(
                    logger,
                    "resume_evolution",
                    "completed",
                    unique_jobs=evolution_report.sample_size_unique_jobs,
                    unique_employers=evolution_report.sample_size_unique_employers,
                    trends=ctx.evolution_trend_count,
                    gaps=ctx.evolution_gap_count,
                    report_path=evolution_artifacts.markdown_path,
                )
        except Exception as exc:  # Evolution must never break the internship pipeline.
            ctx.record_error(
                stage="resume_evolution",
                category="evolution_error",
                message=str(exc),
            )
            log_stage(
                logger,
                "resume_evolution",
                "failed",
                error_category="evolution_error",
                message=str(exc),
            )

        generated_artifacts: list[ResumeArtifact] = []
        for match in recommended_matches:
            job = jobs_by_id[match.job_id]
            analysis = analyses_by_id[match.job_id]
            plan = build_resume_plan(job, match, analysis, profile_bundle)

            artifact = generate_resume_pair(
                plan,
                settings.generated_output_dir,
                formats=settings.resume_formats,
            )
            val_result = validate_generated_resume_pair(plan, artifact, job, profile_bundle)
            if not val_result.passed:
                artifact = generate_resume_pair(
                    plan,
                    settings.generated_output_dir,
                    formats=settings.resume_formats,
                )
                val_result = validate_generated_resume_pair(plan, artifact, job, profile_bundle)

            artifact.validation_status = "PASSED" if val_result.passed else "FAILED"
            generated_artifacts.append(artifact)
            if val_result.passed:
                if artifact.pdf_path_or_url:
                    ctx.generated_pdf_count += 1
                if artifact.docx_path_or_url:
                    ctx.generated_docx_count += 1
            else:
                ctx.validation_failure_count += 1

            # Phase 6: Build and save per-job manual application guide
            verification = verifications_by_id[job.job_id]
            guide = build_application_guide(job, verification, analysis, artifact)
            write_application_guide_markdown(guide, settings.generated_output_dir)

            evolution_note = (
                build_job_evolution_note(evolution_report, analysis)
                if evolution_report is not None
                else ""
            )

            report_entries.append(
                ReportEntry(
                    job=job,
                    verification=verification,
                    analysis=analysis,
                    match=match,
                    artifact=artifact,
                    guide=guide,
                    evolution_note=evolution_note,
                )
            )

        log_stage(
            logger,
            "resume_generation",
            "completed",
            generated_pdf=ctx.generated_pdf_count,
            generated_docx=ctx.generated_docx_count,
            validation_failures=ctx.validation_failure_count,
        )
        log_stage(
            logger,
            "application_guides",
            "completed",
            guides_count=len(report_entries),
        )

        if history_service.enabled and report_entries:
            try:
                history_service.record_generated(report_entries, ctx.run_id)
            except Exception as exc:
                ctx.record_error(
                    stage="job_history",
                    category="history_write_error",
                    message=str(exc),
                )

    except (DiscoveryQuotaError, IntelligenceQuotaError) as exc:
        ctx.quota_status = "exhausted"
        ctx.record_error(stage="pipeline", category="quota_exceeded", message=str(exc))
        rejection_reasons.append(
            redact_pii_text(f"Quota exhausted: {exc}", redaction_terms)
        )
        log_stage(
            logger,
            "pipeline",
            "failed",
            error_category="quota_exceeded",
            message=str(exc),
        )
    except (DiscoveryAuthError, IntelligenceAuthError) as exc:
        ctx.record_error(stage="pipeline", category="auth_error", message=str(exc))
        rejection_reasons.append(
            redact_pii_text(f"Auth error: {exc}", redaction_terms)
        )
        log_stage(
            logger,
            "pipeline",
            "failed",
            error_category="auth_error",
            message=str(exc),
        )
    except IntelligenceError as exc:
        category = getattr(exc, "category", "intelligence_error")
        message = str(exc)
        ctx.record_error(stage="pipeline", category=category, message=message)
        rejection_reasons.append(
            redact_pii_text(f"Gemini analysis failed: {message}", redaction_terms)
        )
        log_stage(
            logger,
            "pipeline",
            "failed",
            error_category=category,
            message=message,
        )
    except DiscoveryEndpointRetiredError as exc:
        ctx.record_error(
            stage="pipeline",
            category="discovery_endpoint_retired",
            message=str(exc),
        )
        rejection_reasons.append(
            redact_pii_text(f"Discovery endpoint retired: {exc}", redaction_terms)
        )
        log_stage(
            logger,
            "pipeline",
            "failed",
            error_category="discovery_endpoint_retired",
            message=str(exc),
        )
    except DiscoveryError as exc:
        ctx.record_error(stage="pipeline", category="discovery_error", message=str(exc))
        rejection_reasons.append(
            redact_pii_text(f"Discovery failed: {exc}", redaction_terms)
        )
        log_stage(
            logger,
            "pipeline",
            "failed",
            error_category="discovery_error",
            message=str(exc),
        )
    finally:
        ctx.finish()

    # Phase 6: Always generate HTML + PDF report (including partial and no-match runs)
    preliminary_record = RunRecord(
        run_id=ctx.run_id,
        started_at=ctx.started_at,
        completed_at=ctx.completed_at,
        counts=ctx.to_counts_dict(),
        errors=ctx.errors,
        quota_status=ctx.quota_status,
    )
    report_artifacts = generate_report_artifacts(
        preliminary_record,
        report_entries,
        settings.generated_output_dir,
        rejection_reasons=rejection_reasons,
        evolution_summary=evolution_summary,
    )
    log_stage(
        logger,
        "reporting",
        "completed",
        html_path=report_artifacts.html_path,
        pdf_path=report_artifacts.pdf_path,
        is_partial=report_artifacts.is_partial_run,
        is_no_match=report_artifacts.is_no_match_run,
    )

    # Phase 8: Upload artifacts to Drive and email the report. Delivery failures
    # are recorded but never delete local artifacts or break the report.
    (
        active_drive,
        active_email,
        drive_config_error,
        gmail_config_error,
    ) = _build_delivery_clients(settings, drive_client, email_client)
    # Do not resend a report email when every entry in this run was already
    # delivered by Gmail in an earlier partial-delivery attempt.
    previous_gmail_delivered = False
    if report_entries and history is not None:
        previous_gmail_delivered = all(
            (existing := find_history_record(history, entry.job)) is not None
            and existing.gmail_delivered_at is not None
            for entry in report_entries
        )
    delivery = None
    try:
        delivery = deliver_run_artifacts(
            settings,
            run_record=preliminary_record,
            report_artifacts=report_artifacts,
            entries=report_entries,
            evolution_artifacts=evolution_artifacts,
            drive_client=active_drive,
            email_client=active_email,
            rejection_reasons=rejection_reasons,
            evolution_summary=evolution_summary,
            history=history,
            skip_email=previous_gmail_delivered,
            drive_config_error=drive_config_error,
            gmail_config_error=gmail_config_error,
        )
        ctx.drive_upload_count = delivery.drive.succeeded
        ctx.delivery_failure_count = delivery.drive.failed + delivery.gmail.failed
        for category, message in delivery_failure_details(delivery):
            ctx.record_error(
                stage="delivery", category=category, message=message
            )
        log_stage(
            logger,
            "delivery",
            "completed",
            drive_status=delivery.drive.status.value,
            gmail_status=delivery.gmail.status.value,
            drive_uploads=delivery.drive.succeeded,
            drive_failures=delivery.drive.failed,
            gmail_failures=delivery.gmail.failed,
        )
    except Exception as exc:
        ctx.record_error(stage="delivery", category="delivery_error", message=str(exc))
        log_stage(
            logger,
            "delivery",
            "failed",
            error_category="delivery_error",
            message=str(exc),
        )

    delivery_status = summarize_delivery_status(delivery) if delivery else "failed"
    preliminary_record.delivery_status = delivery_status
    preliminary_record.counts = ctx.to_counts_dict()
    preliminary_record.errors = list(ctx.errors)

    # Phase 8: finalize durable history only after delivery outcomes are known.
    if history_service.enabled:
        try:
            failures = delivery_failure_messages(delivery) if delivery else [
                "Delivery did not complete."
            ]
            drive_channel_delivered = bool(
                delivery and delivery.drive.status == DeliveryStatus.SUCCESS
            )
            gmail_channel_delivered = bool(
                delivery and delivery.gmail.status == DeliveryStatus.SUCCESS
            )
            if report_entries and delivery_status == "success" and delivery:
                history_service.record_reported(
                    report_entries,
                    report_id=ctx.run_id,
                    report_links=delivery.report_links,
                    resume_links=delivery.resume_links,
                    drive_folder_url=delivery.drive_folder_url,
                    delivery_failures=failures,
                    drive_delivered=drive_channel_delivered,
                    gmail_delivered=gmail_channel_delivered,
                )
            elif report_entries and delivery_status == "partial" and delivery:
                history_service.record_delivery_partial(
                    report_entries,
                    report_id=ctx.run_id,
                    report_links=delivery.report_links,
                    resume_links=delivery.resume_links,
                    drive_folder_url=delivery.drive_folder_url,
                    delivery_failures=failures,
                    drive_delivered=drive_channel_delivered,
                    gmail_delivered=gmail_channel_delivered,
                )
            elif report_entries and delivery_status == "failed":
                history_service.record_delivery_failure(
                    [entry.job for entry in report_entries], failures
                )
            history_service.record_run(
                preliminary_record,
                history_skipped_count=ctx.history_skipped_count,
                delivery_status=delivery_status,
            )
            log_stage(
                logger,
                "job_history",
                "completed",
                backend=history_service.describe(),
                delivery_status=delivery_status,
                history_skipped=ctx.history_skipped_count,
            )
        except Exception as exc:
            ctx.record_error(
                stage="job_history",
                category="history_write_error",
                message=str(exc),
            )
            preliminary_record.counts = ctx.to_counts_dict()
            preliminary_record.errors = list(ctx.errors)
            log_stage(
                logger,
                "job_history",
                "failed",
                error_category="history_write_error",
                message=str(exc),
            )

    log_stage(
        logger,
        "startup",
        "completed",
        counts=ctx.to_counts_dict(),
        quota_status=ctx.quota_status,
        delivery_status=delivery_status,
    )
    return preliminary_record
