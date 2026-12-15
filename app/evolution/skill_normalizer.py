"""Deterministic skill extraction and canonicalisation for Resume Evolution (PRD Section 8.2)."""

from __future__ import annotations

import re

# Each entry maps a readable display name to its accepted aliases. The canonical key is
# derived from the display name so trend aggregation never depends on spelling variants.
_SKILL_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Java", ("java",)),
    ("JavaScript", ("javascript", "java script", "js")),
    ("TypeScript", ("typescript", "type script")),
    ("SQL", ("sql",)),
    ("Python", ("python",)),
    ("Spring Boot", ("spring boot", "springboot", "spring-boot")),
    ("Spring Data JPA", ("spring data jpa", "jpa", "spring jpa")),
    ("Spring MVC", ("spring mvc",)),
    ("Spring Security", ("spring security",)),
    ("REST APIs", ("rest apis", "rest api", "restful apis", "restful api")),
    ("JDBC", ("jdbc",)),
    ("Hibernate", ("hibernate",)),
    ("React.js", ("react.js", "reactjs", "react")),
    ("HTML", ("html", "html5")),
    ("CSS", ("css", "css3")),
    ("Node.js", ("node.js", "nodejs", "node js")),
    ("Express.js", ("express.js", "expressjs", "express js")),
    ("GraphQL", ("graphql",)),
    ("gRPC", ("grpc",)),
    ("MySQL", ("mysql",)),
    ("PostgreSQL", ("postgresql", "postgres")),
    ("MongoDB", ("mongodb", "mongo db")),
    ("Oracle", ("oracle", "oracle db", "oracle database")),
    ("Redis", ("redis",)),
    ("Data Structures & Algorithms", (
        "data structures & algorithms",
        "data structures and algorithms",
        "data structures",
        "dsa",
    )),
    ("OOP", ("oop", "object oriented programming", "object-oriented programming")),
    ("DBMS", ("dbms", "database management system", "database management systems")),
    ("System Design", ("system design",)),
    ("Unit Testing", ("unit testing", "unit tests")),
    ("JUnit", ("junit", "junit 5")),
    ("Mockito", ("mockito",)),
    ("Maven", ("maven",)),
    ("Gradle", ("gradle",)),
    ("Git", ("git",)),
    ("GitHub", ("github",)),
    ("GitHub Actions", ("github actions",)),
    ("CI/CD", ("ci/cd", "ci cd", "cicd", "continuous integration", "continuous delivery")),
    ("Docker", ("docker",)),
    ("Kubernetes", ("kubernetes", "k8s")),
    ("Kafka", ("kafka", "apache kafka")),
    ("RabbitMQ", ("rabbitmq",)),
    ("Microservices", ("microservices", "micro services", "microservice")),
    ("AWS", ("aws", "amazon web services")),
    ("Azure", ("azure", "microsoft azure")),
    ("GCP", ("gcp", "google cloud platform", "google cloud")),
    ("Firebase", ("firebase",)),
    ("Firestore", ("firestore",)),
    ("Gemini API", ("gemini api", "gemini")),
    ("Terraform", ("terraform",)),
    ("Jenkins", ("jenkins",)),
    ("Linux", ("linux",)),
    ("Bash", ("bash", "shell scripting")),
    ("Nginx", ("nginx",)),
    ("Elasticsearch", ("elasticsearch",)),
    ("IntelliJ IDEA", ("intellij idea", "intellij")),
    ("VS Code", ("vs code", "visual studio code")),
    ("Eclipse", ("eclipse", "eclipse ide")),
)

SKILL_DISPLAY: dict[str, str] = {}
SKILL_ALIASES: dict[str, str] = {}

for _display, _aliases in _SKILL_SPECS:
    _canonical = _display.strip().lower()
    SKILL_DISPLAY[_canonical] = _display
    for _alias in (_display, *_aliases):
        SKILL_ALIASES[_alias.strip().lower()] = _canonical

_ALIAS_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_+#])("
    + "|".join(
        sorted((re.escape(alias) for alias in SKILL_ALIASES), key=len, reverse=True)
    )
    + r")(?![A-Za-z0-9_+#])",
    re.IGNORECASE,
)


def canonicalize_skill(name: str) -> str:
    """Return a stable canonical key for a skill name or alias."""
    cleaned = " ".join((name or "").strip().lower().split())
    if not cleaned:
        return ""
    if cleaned in SKILL_ALIASES:
        return SKILL_ALIASES[cleaned]
    # Remove common trailing separators without changing meaningful tokens such as CI/CD.
    cleaned = cleaned.strip(".,;:()[]{}")
    return SKILL_ALIASES.get(cleaned, cleaned)


def display_skill(name: str) -> str:
    """Return the readable display name for a canonical key or alias."""
    key = canonicalize_skill(name)
    if key in SKILL_DISPLAY:
        return SKILL_DISPLAY[key]
    return (name or "").strip()


def normalize_skill_list(skills: list[str] | tuple[str, ...]) -> list[str]:
    """Normalise, deduplicate, and display-normalise a list of skill strings."""
    normalised: list[str] = []
    seen: set[str] = set()
    for raw in skills:
        for part in re.split(r"[,;]", str(raw)):
            key = canonicalize_skill(part)
            if not key or key in seen:
                continue
            seen.add(key)
            normalised.append(display_skill(key))
    return normalised


def extract_skills_from_text(text: str) -> list[str]:
    """Extract known skill tokens from free text without inventing unknown skills."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _ALIAS_PATTERN.finditer(text):
        key = canonicalize_skill(match.group(1))
        if not key or key in seen:
            continue
        seen.add(key)
        found.append(display_skill(key))
    return found
