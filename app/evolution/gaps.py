"""Evidence-based skill gap analysis and learning roadmap (PRD Sections 8.2-8.4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.database.models import (
    CandidateProfile,
    JobAnalysisResult,
    JobSkillDemand,
    LearningProgress,
    LearningRoadmap,
    LearningRoadmapStep,
    LearningStatus,
    ResumeEvolutionReport,
    SkillGap,
    SkillEvidence,
    SkillProficiency,
    SkillTrend,
)
from app.evolution.demand import (
    RELEVANT_ROLE_SEGMENTS,
    filter_demand_records,
)
from app.evolution.skill_normalizer import canonicalize_skill, display_skill
from app.evolution.time_window import as_utc

_CONFIRMED_STATUSES = {"confirmed", "user_confirmed"}


@dataclass(frozen=True)
class LearningPlan:
    """Curated, non-fabricated learning and evidence-building guidance for a skill."""

    effort_label: str
    effort_points: int
    learning_task: str
    evidence_action: str
    resume_suggestion: str


_GENERIC_PLAN = LearningPlan(
    effort_label="Not estimated (scope first) - estimate only",
    effort_points=5,
    learning_task=(
        "Scope the {skill} requirement against your current Java/backend stack, then complete "
        "one guided tutorial or official quick-start."
    ),
    evidence_action=(
        "Add one small, clearly scoped feature or test that uses {skill} in an existing project, "
        "and document the setup, commands, and verified result."
    ),
    resume_suggestion=(
        "After you complete and confirm work using {skill}, add one specific resume bullet "
        "describing what you implemented, the tools used, and a verified outcome. "
        "Do not add it before confirmation."
    ),
)

_PLANS: dict[str, LearningPlan] = {
    "docker": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=7,
        learning_task=(
            "Learn container basics, image layers, and how to write a Dockerfile for a "
            "Java/Spring Boot service."
        ),
        evidence_action=(
            "Add a Dockerfile (and optionally docker-compose) to one existing project, document "
            "build/run commands, and record what you verified."
        ),
        resume_suggestion=(
            "After you complete and confirm the container setup, add a bullet describing the "
            "Dockerfile/docker-compose work, the service it runs, and the verified build/run result. "
            "Do not add Docker to your resume before confirmation."
        ),
    ),
    "kubernetes": LearningPlan(
        effort_label="High (6+ weeks) - estimate only",
        effort_points=2,
        learning_task=(
            "Learn pods, deployments, services, and config maps, then deploy a containerised app "
            "to a local kind/minikube cluster."
        ),
        evidence_action=(
            "Create Kubernetes manifests for one small service and document a local deployment "
            "with verification steps."
        ),
        resume_suggestion=(
            "After you complete and confirm the deployment, add a bullet describing the manifests, "
            "local cluster deployment, and verified outcome. Do not add Kubernetes before confirmation."
        ),
    ),
    "kafka": LearningPlan(
        effort_label="High (4-6 weeks) - estimate only",
        effort_points=3,
        learning_task=(
            "Learn producers, consumers, topics, and consumer groups, then build a small "
            "event-driven feature."
        ),
        evidence_action=(
            "Add an event-publishing and consuming flow to a project with a documented test that "
            "verifies message delivery."
        ),
        resume_suggestion=(
            "After you complete and confirm the event flow, add a bullet describing the producer/"
            "consumer implementation and the verified delivery test. Do not add Kafka before confirmation."
        ),
    ),
    "aws": LearningPlan(
        effort_label="Medium-High (4-6 weeks) - estimate only",
        effort_points=4,
        learning_task=(
            "Learn core free-tier services (IAM, EC2/S3/Lambda) and cost-control basics before "
            "deploying anything."
        ),
        evidence_action=(
            "Deploy one small service or static artifact using free-tier-eligible resources only; "
            "document quotas and teardown steps."
        ),
        resume_suggestion=(
            "After you complete and confirm the deployment, add a bullet describing the service, "
            "free-tier resources used, and verified result. Do not add AWS before confirmation."
        ),
    ),
    "azure": LearningPlan(
        effort_label="Medium-High (4-6 weeks) - estimate only",
        effort_points=4,
        learning_task="Learn core Azure free-tier services and cost controls before deploying.",
        evidence_action=(
            "Deploy one small service using free-tier-eligible resources only; document quotas and "
            "teardown steps."
        ),
        resume_suggestion=(
            "After you complete and confirm the deployment, add a bullet describing the Azure "
            "resources and verified result. Do not add Azure before confirmation."
        ),
    ),
    "gcp": LearningPlan(
        effort_label="Medium-High (4-6 weeks) - estimate only",
        effort_points=4,
        learning_task="Learn core Google Cloud free-tier services and cost controls before deploying.",
        evidence_action=(
            "Deploy one small service using free-tier-eligible resources only; document quotas and "
            "teardown steps."
        ),
        resume_suggestion=(
            "After you complete and confirm the deployment, add a bullet describing the Google Cloud "
            "resources and verified result. Do not add GCP before confirmation."
        ),
    ),
    "microservices": LearningPlan(
        effort_label="High (4-6 weeks) - estimate only",
        effort_points=3,
        learning_task=(
            "Learn service boundaries, REST contracts, and failure handling between services."
        ),
        evidence_action=(
            "Split one module into two small services with documented contracts and an integration test."
        ),
        resume_suggestion=(
            "After you complete and confirm the split, add a bullet describing the service boundaries, "
            "contracts, and integration test. Do not add microservices before confirmation."
        ),
    ),
    "postgresql": LearningPlan(
        effort_label="Low (1-2 weeks) - estimate only",
        effort_points=8,
        learning_task="Learn PostgreSQL schema design, constraints, and migration basics.",
        evidence_action=(
            "Migrate one project schema to PostgreSQL and document the migration plus query tests."
        ),
        resume_suggestion=(
            "After you complete and confirm the migration, add a bullet describing the PostgreSQL "
            "schema/migration and verified queries. Do not add PostgreSQL before confirmation."
        ),
    ),
    "redis": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=7,
        learning_task="Learn caching patterns, TTLs, and cache invalidation.",
        evidence_action=(
            "Add a cache to one read-heavy endpoint with a documented behaviour test before and after."
        ),
        resume_suggestion=(
            "After you complete and confirm the cache, add a bullet describing the caching pattern, "
            "invalidation approach, and verified behaviour. Do not add Redis before confirmation."
        ),
    ),
    "mongodb": LearningPlan(
        effort_label="Low (1-2 weeks) - estimate only",
        effort_points=8,
        learning_task="Learn document modelling and CRUD/query patterns in MongoDB.",
        evidence_action=(
            "Add a small document-backed feature with documented queries and tests."
        ),
        resume_suggestion=(
            "After you complete and confirm the feature, add a bullet describing the document model, "
            "queries, and tests. Do not add MongoDB before confirmation."
        ),
    ),
    "graphql": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=6,
        learning_task="Learn schema design, resolvers, and query limits in GraphQL.",
        evidence_action=(
            "Expose a read-only GraphQL endpoint for one existing dataset and document sample queries."
        ),
        resume_suggestion=(
            "After you complete and confirm the endpoint, add a bullet describing the schema, "
            "resolvers, and verified queries. Do not add GraphQL before confirmation."
        ),
    ),
    "typescript": LearningPlan(
        effort_label="Low (1-2 weeks) - estimate only",
        effort_points=8,
        learning_task="Learn TypeScript types, interfaces, and strict-mode basics.",
        evidence_action=(
            "Convert one small React component or utility module to TypeScript and document type checks."
        ),
        resume_suggestion=(
            "After you complete and confirm the conversion, add a bullet describing the typed module "
            "and verification. Do not add TypeScript before confirmation."
        ),
    ),
    "node.js": LearningPlan(
        effort_label="Low-Medium (2-3 weeks) - estimate only",
        effort_points=6,
        learning_task="Learn Node.js/Express routing, middleware, and error handling.",
        evidence_action=(
            "Build a small REST endpoint with validation and tests, and document how it runs."
        ),
        resume_suggestion=(
            "After you complete and confirm the endpoint, add a bullet describing the Node.js/Express "
            "implementation and tests. Do not add Node.js before confirmation."
        ),
    ),
    "python": LearningPlan(
        effort_label="Medium (2-4 weeks) - estimate only",
        effort_points=5,
        learning_task="Learn Python syntax, virtual environments, and testing basics.",
        evidence_action="Automate one small task with tests and document setup/run steps.",
        resume_suggestion=(
            "After you complete and confirm the automation, add a bullet describing the Python task "
            "and tests. Do not add Python before confirmation."
        ),
    ),
    "junit": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=9,
        learning_task="Learn JUnit 5 structure, assertions, and test lifecycle.",
        evidence_action=(
            "Add unit tests for one service class and document the key cases covered."
        ),
        resume_suggestion=(
            "After you complete and confirm the tests, add a bullet describing the JUnit coverage "
            "and verified cases. Do not add JUnit before confirmation."
        ),
    ),
    "hibernate": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=6,
        learning_task="Learn entity mapping, relationships, and query behaviour in Hibernate.",
        evidence_action=(
            "Model one relationship in a project and document the mapping plus tests."
        ),
        resume_suggestion=(
            "After you complete and confirm the mapping, add a bullet describing the entity "
            "relationships and tests. Do not add Hibernate before confirmation."
        ),
    ),
    "maven": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=9,
        learning_task="Learn Maven project structure, dependencies, and build lifecycle.",
        evidence_action=(
            "Structure one project as a Maven build and document the build/test commands."
        ),
        resume_suggestion=(
            "After you complete and confirm the build, add a bullet describing the Maven setup and "
            "verified build/test commands. Do not add Maven before confirmation."
        ),
    ),
    "gradle": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=9,
        learning_task="Learn Gradle project structure, dependencies, and build lifecycle.",
        evidence_action=(
            "Structure one project as a Gradle build and document the build/test commands."
        ),
        resume_suggestion=(
            "After you complete and confirm the build, add a bullet describing the Gradle setup and "
            "verified build/test commands. Do not add Gradle before confirmation."
        ),
    ),
    "ci/cd": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=7,
        learning_task="Learn pipeline stages, test automation, and secret handling.",
        evidence_action=(
            "Add a GitHub Actions workflow that runs tests on push and document the checks."
        ),
        resume_suggestion=(
            "After you complete and confirm the workflow, add a bullet describing the CI pipeline "
            "and verified test run. Do not add CI/CD before confirmation."
        ),
    ),
    "github actions": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=8,
        learning_task="Learn workflow syntax, triggers, and dependency caching.",
        evidence_action=(
            "Add a workflow that runs tests and uploads a build artifact."
        ),
        resume_suggestion=(
            "After you complete and confirm the workflow, add a bullet describing the automation "
            "and verified run. Do not add GitHub Actions before confirmation."
        ),
    ),
    "spring security": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=6,
        learning_task="Learn authentication/authorisation filters and password handling.",
        evidence_action=(
            "Add form or token authentication to one small API with documented access tests."
        ),
        resume_suggestion=(
            "After you complete and confirm authentication, add a bullet describing the security "
            "configuration and access tests. Do not add Spring Security before confirmation."
        ),
    ),
    "spring mvc": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=7,
        learning_task="Learn controllers, validation, and exception handling in Spring MVC.",
        evidence_action="Add a validated CRUD endpoint with error handling and tests.",
        resume_suggestion=(
            "After you complete and confirm the endpoint, add a bullet describing the controller, "
            "validation, and tests. Do not add Spring MVC before confirmation."
        ),
    ),
    "system design": LearningPlan(
        effort_label="High (6+ weeks) - estimate only",
        effort_points=2,
        learning_task="Learn scalability, caching, and trade-off reasoning.",
        evidence_action=(
            "Write a short design note for one project covering data model, bottlenecks, and trade-offs."
        ),
        resume_suggestion=(
            "After you complete and confirm the design work, add a bullet or project note describing "
            "the design decisions and trade-offs. Do not claim system-design expertise before confirmation."
        ),
    ),
    "linux": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=7,
        learning_task="Learn shell navigation, permissions, and process management.",
        evidence_action=(
            "Document a reproducible local setup script and verify it on a clean environment."
        ),
        resume_suggestion=(
            "After you complete and confirm the setup, add a bullet describing the Linux workflow "
            "and verified environment. Do not add Linux before confirmation."
        ),
    ),
    "bash": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=8,
        learning_task="Learn shell scripting basics, error handling, and safe file operations.",
        evidence_action=(
            "Write one small automation script with input checks and document its verified behaviour."
        ),
        resume_suggestion=(
            "After you complete and confirm the script, add a bullet describing the automation and "
            "verified behaviour. Do not add Bash before confirmation."
        ),
    ),
    "terraform": LearningPlan(
        effort_label="High (4-6 weeks) - estimate only",
        effort_points=2,
        learning_task="Learn infrastructure-as-code basics and state safety.",
        evidence_action=(
            "Define one small free-tier resource in Terraform with plan/apply/destroy documented."
        ),
        resume_suggestion=(
            "After you complete and confirm the resource lifecycle, add a bullet describing the "
            "Terraform configuration and verified plan/apply/destroy. Do not add Terraform before confirmation."
        ),
    ),
    "jenkins": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=5,
        learning_task="Learn Jenkins pipeline stages, agents, and credential handling.",
        evidence_action="Create a small pipeline that builds and tests one project.",
        resume_suggestion=(
            "After you complete and confirm the pipeline, add a bullet describing the stages and "
            "verified build. Do not add Jenkins before confirmation."
        ),
    ),
    "rabbitmq": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=5,
        learning_task="Learn queues, exchanges, and acknowledgements in RabbitMQ.",
        evidence_action="Add a small queue-based workflow with a delivery test.",
        resume_suggestion=(
            "After you complete and confirm the workflow, add a bullet describing the queue design "
            "and delivery test. Do not add RabbitMQ before confirmation."
        ),
    ),
    "elasticsearch": LearningPlan(
        effort_label="Medium-High (4-6 weeks) - estimate only",
        effort_points=4,
        learning_task="Learn indexing and query basics in Elasticsearch.",
        evidence_action="Index a small dataset and document sample searches and relevance checks.",
        resume_suggestion=(
            "After you complete and confirm the search work, add a bullet describing the index, "
            "queries, and verified results. Do not add Elasticsearch before confirmation."
        ),
    ),
    "nginx": LearningPlan(
        effort_label="Low-Medium (1-2 weeks) - estimate only",
        effort_points=6,
        learning_task="Learn reverse-proxy and static-file serving basics.",
        evidence_action=(
            "Put one local service behind Nginx and document the configuration and verification."
        ),
        resume_suggestion=(
            "After you complete and confirm the proxy setup, add a bullet describing the Nginx "
            "configuration and verified routing. Do not add Nginx before confirmation."
        ),
    ),
    "grpc": LearningPlan(
        effort_label="Medium-High (3-4 weeks) - estimate only",
        effort_points=4,
        learning_task="Learn protobuf contracts and unary RPCs.",
        evidence_action=(
            "Add one gRPC endpoint alongside an existing service with a contract test."
        ),
        resume_suggestion=(
            "After you complete and confirm the endpoint, add a bullet describing the protobuf "
            "contract and contract test. Do not add gRPC before confirmation."
        ),
    ),
    "oracle": LearningPlan(
        effort_label="Medium (2-3 weeks) - estimate only",
        effort_points=5,
        learning_task="Learn Oracle schema and query basics relevant to Java persistence.",
        evidence_action=(
            "Run a small schema/query exercise and document the differences from MySQL."
        ),
        resume_suggestion=(
            "After you complete and confirm the exercise, add a bullet describing the Oracle schema "
            "work and verified queries. Do not add Oracle before confirmation."
        ),
    ),
    "unit testing": LearningPlan(
        effort_label="Low (1 week) - estimate only",
        effort_points=8,
        learning_task="Learn test design, assertions, and edge-case selection.",
        evidence_action="Add a focused test suite for one module and document the cases covered.",
        resume_suggestion=(
            "After you complete and confirm the suite, add a bullet describing the tested module "
            "and verified cases. Do not add unit-testing claims before confirmation."
        ),
    ),
}


def _plan_for(skill_key: str) -> LearningPlan:
    return _PLANS.get(skill_key, _GENERIC_PLAN)


def _profile_skill_index(profile: CandidateProfile) -> dict[str, SkillEvidence]:
    return {canonicalize_skill(skill.skill): skill for skill in profile.skills}


def classify_candidate_status(
    profile: CandidateProfile,
    skill: str,
) -> tuple[SkillProficiency, bool]:
    """Return the candidate's confirmed proficiency status and confirmation flag."""
    evidence = _profile_skill_index(profile).get(canonicalize_skill(skill))
    if evidence is None:
        return SkillProficiency.NOT_YET_DEMONSTRATED, False
    confirmed = (evidence.status or "").strip().lower() in _CONFIRMED_STATUSES
    return evidence.proficiency, confirmed


def _is_gap(proficiency: SkillProficiency, confirmed: bool) -> bool:
    if not confirmed:
        return True
    return proficiency in {SkillProficiency.LEARNING, SkillProficiency.NOT_YET_DEMONSTRATED}


def _roles_for_skill(records: list[JobSkillDemand]) -> dict[str, set[str]]:
    roles: dict[str, set[str]] = {}
    for record in records:
        keys = {
            canonicalize_skill(skill)
            for skill in (*record.required_skills, *record.preferred_skills)
        }
        for key in keys:
            if key:
                roles.setdefault(key, set()).add(record.role_segment)
    return roles


def build_skill_gaps(
    trends: list[SkillTrend],
    records: list[JobSkillDemand],
    profile: CandidateProfile,
    *,
    total_unique_jobs: int,
    min_unique_jobs: int,
    window_start: datetime,
    window_end: datetime,
) -> tuple[list[SkillGap], list[str]]:
    """Build ranked gaps and return skills excluded for appearing in too few jobs."""
    window_records = filter_demand_records(records, window_start, window_end)
    roles_by_skill = _roles_for_skill(window_records)
    profile_index = _profile_skill_index(profile)

    gaps: list[SkillGap] = []
    excluded: list[str] = []

    for trend in trends:
        if trend.requirement_job_count <= 0:
            continue

        key = canonicalize_skill(trend.skill)
        evidence = profile_index.get(key)
        if evidence is not None:
            proficiency = evidence.proficiency
            confirmed = (evidence.status or "").strip().lower() in _CONFIRMED_STATUSES
        else:
            proficiency = SkillProficiency.NOT_YET_DEMONSTRATED
            confirmed = False

        if not _is_gap(proficiency, confirmed):
            continue

        if trend.requirement_job_count < max(2, min_unique_jobs):
            excluded.append(trend.skill)
            continue

        plan = _plan_for(key)
        roles = sorted(roles_by_skill.get(key, []))
        relevance = 1.0 if any(role in RELEVANT_ROLE_SEGMENTS for role in roles) else 0.6
        frequency_ratio = min(
            1.0, trend.requirement_job_count / max(1, total_unique_jobs)
        )
        mandatory_ratio = min(
            1.0, trend.mandatory_count / max(1, trend.requirement_job_count)
        )
        priority_score = min(
            100,
            max(
                0,
                round(
                    40 * frequency_ratio
                    + 30 * mandatory_ratio
                    + 20 * relevance
                    + 10 * (plan.effort_points / 10)
                ),
            ),
        )

        rationale_parts = [
            f"Required in {trend.mandatory_count} of {total_unique_jobs} unique verified jobs "
            f"({frequency_ratio:.0%} of the sample) and preferred in {trend.preferred_count}.",
            f"Seen across {trend.count_unique_employers} employer(s) in role segment(s): "
            f"{', '.join(roles) or 'Unspecified'}.",
        ]
        if trend.mandatory_count == 0:
            rationale_parts.append(
                "Preferred-only demand; this is not a mandatory eligibility blocker."
            )
        if not confirmed:
            rationale_parts.append(
                "The candidate profile has no confirmed evidence for this skill."
            )
        else:
            rationale_parts.append(f"Candidate status: {proficiency.value}.")
        rationale_parts.append(f"{plan.effort_label}.")

        gaps.append(
            SkillGap(
                skill=trend.skill,
                candidate_status=proficiency,
                candidate_evidence_confirmed=confirmed,
                role_segments=roles,
                count_unique_jobs=trend.count_unique_jobs,
                count_unique_employers=trend.count_unique_employers,
                mandatory_count=trend.mandatory_count,
                preferred_count=trend.preferred_count,
                frequency_ratio=frequency_ratio,
                mandatory_ratio=mandatory_ratio,
                priority_score=priority_score,
                priority_rank=1,
                estimated_effort=plan.effort_label,
                learning_task=plan.learning_task.replace("{skill}", trend.skill),
                evidence_building_action=plan.evidence_action.replace(
                    "{skill}", trend.skill
                ),
                resume_update_suggestion=plan.resume_suggestion.replace(
                    "{skill}", trend.skill
                ),
                rationale=" ".join(rationale_parts),
                window_start=as_utc(window_start),
                window_end=as_utc(window_end),
            )
        )

    gaps.sort(
        key=lambda gap: (
            -gap.priority_score,
            -gap.mandatory_count,
            -gap.count_unique_jobs,
            gap.skill.lower(),
        )
    )
    for rank, gap in enumerate(gaps, start=1):
        gap.priority_rank = rank

    return gaps, excluded


def build_learning_roadmap(
    gaps: list[SkillGap],
    progress: list[LearningProgress],
    *,
    max_steps: int,
    window_start: datetime,
    window_end: datetime,
) -> LearningRoadmap:
    """Create an ordered learning roadmap with explicit user-confirmed progress."""
    progress_by_skill = {
        canonicalize_skill(record.skill): record
        for record in progress
        if canonicalize_skill(record.skill)
    }

    steps: list[LearningRoadmapStep] = []
    for gap in gaps[: max(1, max_steps)]:
        progress_record = progress_by_skill.get(canonicalize_skill(gap.skill))
        steps.append(
            LearningRoadmapStep(
                rank=gap.priority_rank,
                skill=gap.skill,
                priority_score=gap.priority_score,
                candidate_status=gap.candidate_status,
                learning_task=gap.learning_task,
                evidence_building_action=gap.evidence_building_action,
                estimated_effort=gap.estimated_effort,
                resume_update_suggestion=gap.resume_update_suggestion,
                progress_status=(
                    progress_record.status
                    if progress_record is not None
                    else LearningStatus.NOT_STARTED
                ),
            )
        )

    if not gaps:
        direction_note = (
            "No recurring gaps met the evidence threshold. Keep consolidating Java/Spring Boot "
            "project evidence instead of adding new technologies for their own sake."
        )
    elif any(
        role not in RELEVANT_ROLE_SEGMENTS for gap in gaps for role in gap.role_segments
    ):
        direction_note = (
            "Some gaps come from adjacent software roles. Prioritise the steps that strengthen "
            "the Java/backend direction and treat the rest as optional."
        )
    else:
        direction_note = (
            "All prioritised gaps come from Java/backend, Spring Boot, full-stack, or SDE roles, "
            "so the roadmap stays aligned with the target direction."
        )

    return LearningRoadmap(
        generated_at=as_utc(window_end),
        window_start=as_utc(window_start),
        window_end=as_utc(window_end),
        direction_note=direction_note,
        steps=steps,
    )


def build_job_evolution_note(
    report: ResumeEvolutionReport,
    analysis: JobAnalysisResult,
) -> str:
    """Return a short, job-relevant Resume Evolution note or an empty string."""
    if not report.gaps or report.sample_size_unique_jobs <= 0:
        return ""

    job_keys = {
        canonicalize_skill(skill)
        for skill in (*analysis.required_skills, *analysis.preferred_skills)
        if canonicalize_skill(skill)
    }
    relevant = [gap for gap in report.gaps if canonicalize_skill(gap.skill) in job_keys]
    if not relevant:
        return ""

    gap = relevant[0]
    if gap.mandatory_count > 0:
        demand = f"required by {gap.mandatory_count}"
    else:
        demand = f"preferred by {gap.preferred_count}"

    return (
        f"Resume Evolution: {display_skill(gap.skill)} is {demand} of "
        f"{report.sample_size_unique_jobs} verified jobs in this window and is not yet evidenced "
        "in your confirmed profile. Do not add it to this resume until you complete and confirm the work."
    )
