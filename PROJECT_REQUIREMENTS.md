# AI Internship Hunting Agent — Project Requirements Summary

> **Source of Truth**: `AI_Internship_Hunting_Agent_PRD_Antigravity_v1.2.docx` (PRD v1.1, 14 December 2026)  
> **Target Operating Budget**: ₹0 using approved free tiers  
> **Primary Execution Target**: GitHub Actions (Monday, Wednesday, Friday; 7:30 AM Asia/Kolkata / 02:00 UTC + manual `workflow_dispatch`)

---

## 1. Purpose & Core Outcomes

Build a cloud-executed AI Internship Hunting Agent that:

1. Discovers software-development internships matching the candidate's target roles, location preferences, and 2028 graduation timeline.
2. Verifies opportunities against official employer sources (`VERIFIED_OPEN`, `CLOSED`, `UNVERIFIED`, `DUPLICATE`, `REJECTED`).
3. Evaluates eligibility and explainable 100-point fit scores grounded strictly in verified candidate facts.
4. Generates job-specific, ATS-friendly PDF and editable DOCX resumes without inventing skills, metrics, or project completion states.
5. Produces company-specific manual application guides with direct official links (never auto-applying).
6. Persists job history across ephemeral cloud runs to avoid duplicate recommendations.
7. Runs **Resume Evolution** to surface recurring market skill gaps and an evidence-based learning roadmap without auto-adding unconfirmed skills.
8. Delivers reports via Gmail and stores generated artifacts in Google Drive.

---

## 2. Candidate Baseline (Non-PII Summary)

- **Name**: Shiva Komal
- **Education**:
  - B.Tech Computer Science & Engineering, Narsimhareddy Engineering College (2025–present; CGPA 7.87/10; expected graduation: 2028)
  - Diploma in Electrical & Electronics Engineering, Singareni Collieries Polytechnic (completed 2025; CGPA 9.67/10)
- **Technical Skills (Baseline)**:
  - Languages: Java, JavaScript, SQL
  - Backend: Spring Boot, REST APIs, JDBC, Spring Data JPA
  - Frontend: HTML, CSS, JavaScript, React.js
  - Database: MySQL
  - CS Fundamentals: OOP, Data Structures & Algorithms, DBMS
  - Tools: Git, GitHub, IntelliJ IDEA, VS Code, Eclipse
  - AI / Cloud: Gemini API, Firebase, Firestore
- **Projects**:
  - **SlotEasy** — ENT Hospital Appointment System (Java, HTML, CSS, JavaScript, MySQL)
  - **Mind OS** — Personal Productivity Management System (**In Progress**; Java, Spring Boot, React.js, MySQL, Gemini API)
- **Certifications & Achievements**:
  - NPTEL Programming in Java — Gold Certification (12-week course, 4 credits)
  - Hackathon Participant
  - Solved 120+ LeetCode problems using Java (user-confirmed; do not infer topic counts, difficulty split, or ratings)

---

## 3. Target Preferences (Configurable)

- **Target Roles**: Java Developer Intern, Java Backend Intern, Spring Boot Intern, Backend Engineering Intern, Full Stack Intern, Software Engineer Intern, SDE Intern
- **Location Priority**: 1) Hyderabad, 2) Remote (India-eligible), 3) Bengaluru, 4) Other Indian locations selectively
- **Graduation Year**: 2028
- **Internship Preference**: Paid preferred; unpaid only if clearly labelled
- **Schedule**: Monday, Wednesday, Friday targeting 07:30 AM Asia/Kolkata (02:00 UTC)
- **Report Volume**: 3–4 per run (when verified matches exist; never pad); 10–15 weekly target
- **Resume Formats**: PDF + DOCX per selected role (`Company_Role_Shiva_Resume.pdf/.docx`)
- **Application Mode**: Manual user approval only

---

## 4. Functional Modules (FR-01 to FR-14)

- **FR-01 Discovery Engine**: Firecrawl search/extraction with provenance and timestamps.
- **FR-02 Job Verification**: Official employer page verification and status classification.
- **FR-03 Filtering**: Deterministic Python hard eligibility and role/location rules.
- **FR-04 Candidate Profile**: Resume parsing, provenance tracking, separate professional identity file.
- **FR-05 Match Engine**: Explainable 100-point fit scoring (Technical 35, Academic 20, Project 20, Experience/Practice 10, Location 10, Preferred 5).
- **FR-06 Resume Strategy & Writing**: Role-aligned, evidence-backed content planning.
- **FR-07 Resume Output**: Single-column, ATS-readable DOCX (`python-docx`) and PDF (`reportlab`).
- **FR-08 ATS/Content Validation**: Cross-check PDF/DOCX text, sections, unsupported claims.
- **FR-09 Application Guide**: Direct official link, requirements, ordered steps, uncertainties.
- **FR-10 Resume Evolution**: Deduplicated skill trend aggregation, gap map, learning roadmap.
- **FR-11 Reports**: HTML email + PDF report, including partial/empty run reporting.
- **FR-12 Storage & History**: Durable job history, fingerprints, statuses, artifacts across runs.
- **FR-13 Notifications**: Gmail delivery with Google Drive links; artifact retention on email failure.
- **FR-14 Operations**: Structured logs, unique `run_id`, quota guards, manual trigger, health summary.

---

## 5. Security & Integrity Guardrails

- Never commit API keys, OAuth tokens, `.env`, master resume, or personal contact details.
- Never auto-apply to jobs, send recruiter messages, or bypass CAPTCHAs/auth/rate limits.
- Never fabricate skills, metrics, proficiency levels, or project completion states.
- Never fall back to paid tiers or paid hosting without explicit user approval.
