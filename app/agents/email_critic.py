"""EmailCritic node — reviews the draft and decides approve vs revise."""

from __future__ import annotations

import logging
import re

from app.agents.state import ApplicationState
from app.config import load_prompt, settings
from app.models.candidate import CandidateProfile
from app.models.schemas import (
    CompanyResearch,
    EmailCritique,
    EmailDraft,
    JobAnalysis,
    JobInput,
)
from app.services.llm import LLMError, get_llm

logger = logging.getLogger(__name__)

# Deterministic pre-checks. Cheaper and more reliable than asking the model.
BANNED_PHRASES = (
    "i hope this email finds you well",
    "i hope this finds you well",
    "express my keen interest",
    "i am writing to express",
    "excited to apply",
    "thrilled to",
    "i believe i would be a great fit",
    "as a passionate",
    "innovative company",
    "cutting-edge",
    "cutting edge",
    "synergy",
    "game-changing",
    "seamlessly",
    "delve into",
    "tapestry",
    "dear sir or madam",
    "dear sir/madam",
    "to whom it may concern",
)


def email_critic_node(state: ApplicationState) -> dict:
    draft = EmailDraft.model_validate(state.get("email_draft") or {})
    profile = CandidateProfile.model_validate(state["candidate_profile"])
    job = JobInput.model_validate(state["job_data"])
    analysis = JobAnalysis.model_validate(state.get("job_analysis") or {})
    research = CompanyResearch.model_validate(state.get("company_research") or {})

    deterministic_issues = _rule_checks(draft, job, analysis)

    system = load_prompt("email_critic").replace(
        "{threshold}", str(settings.critic_approval_threshold)
    )

    company_block = (
        "\n".join(
            [
                f"What they do: {research.what_they_do}",
                f"Main product: {research.main_product}",
                f"Recent developments: {'; '.join(research.recent_developments)}",
            ]
        )
        if research.grounded
        else "NOT GROUNDED — any claim about this company beyond the job description is unsupported."
    )

    user = (
        f"CANDIDATE PROFILE (the ONLY permitted source of candidate facts):\n"
        f"{profile.to_prompt_block()}\n\n"
        "----------------------------------------\n"
        f"COMPANY: {job.company_name}\n"
        f"ROLE: {analysis.role or job.job_title}\n"
        f"RECIPIENT NAME SUPPLIED: {job.recruiter_name or 'NONE'}\n"
        f"REQUIRED SKILLS: {', '.join(analysis.required_skills) or '(none listed)'}\n\n"
        f"VERIFIED COMPANY INFORMATION:\n{company_block}\n\n"
        f"JOB DESCRIPTION:\n\"\"\"\n{job.job_description[:6000]}\n\"\"\"\n\n"
        "----------------------------------------\n"
        f"EMAIL UNDER REVIEW\n"
        f"Subject: {draft.subject}\n"
        f"Body ({draft.word_count} words; target "
        f"{settings.email_min_words}–{settings.email_max_words}):\n"
        f"\"\"\"\n{draft.body}\n\"\"\"\n\n"
        + (
            "AUTOMATED PRE-CHECKS ALREADY FOUND THESE PROBLEMS — include them in `issues` "
            "and score accordingly:\n" + "\n".join(f"- {i}" for i in deterministic_issues) + "\n\n"
            if deterministic_issues
            else ""
        )
        + "Review this email strictly."
    )

    try:
        critique = get_llm().structured(system, user, EmailCritique, temperature=0.0)
    except LLMError as exc:
        logger.warning("EmailCritic failed for %s: %s", job.company_name, exc)
        # Fail open but flag it — never block a usable draft on a critic outage.
        critique = EmailCritique(
            approved=not deterministic_issues,
            issues=deterministic_issues + [f"Automated review unavailable: {exc}"],
        )
        return {
            "critique": critique.model_dump(),
            "warnings": list(state.get("warnings", [])) + ["Critic unavailable; email not fully reviewed."],
        }

    # Merge rule-based findings and enforce the approval rule ourselves.
    for issue in deterministic_issues:
        if issue not in critique.issues:
            critique.issues.append(issue)

    critique.approved = _approval_rule(critique, deterministic_issues)
    return {"critique": critique.model_dump()}


# ---------------------------------------------------------------------------
def _strip_markdown(text: str) -> str:
    return re.sub(r"\*[^*]*\*|_[^_]*_|```.*?```", "", text, flags=re.DOTALL)


def _rule_checks(
    draft: EmailDraft,
    job: JobInput,
    analysis: JobAnalysis | None = None,
    research: CompanyResearch | None = None,
) -> list[str]:
    issues: list[str] = []
    raw_body = draft.body or ""
    clean = _strip_markdown(raw_body)
    lower = clean.lower()

    for phrase in BANNED_PHRASES:
        if phrase in lower:
            issues.append(f"Contains banned phrase: '{phrase}'.")

    wc = draft.word_count
    if wc < settings.email_min_words:
        issues.append(f"Body is too short ({wc} words, minimum {settings.email_min_words}).")
    elif wc > settings.email_max_words:
        issues.append(f"Body is too long ({wc} words, maximum {settings.email_max_words}).")

    if not draft.subject.strip():
        issues.append("Subject line is empty.")

    if "[" in raw_body and "]" in raw_body:
        if re.search(r"\[[^\]]{2,40}\]", raw_body):
            issues.append("Body contains an unfilled placeholder in square brackets.")

    greeting = re.match(r"\s*(hi|hello|hey|dear)\s+([A-Za-z][\w'-]*)", clean, re.IGNORECASE)
    greeted = greeting.group(2) if greeting else ""
    generic_greetings = {"there", "team", "hiring", "all", "folks", "everyone"}

    if not job.recruiter_name.strip():
        if greeted and greeted.lower() not in generic_greetings:
            issues.append(
                f"Greeting invents a recipient name ('{greeted}') that was not supplied."
            )
    elif greeted and greeted.lower() not in generic_greetings:
        known = {
            part.lower().strip(".,")
            for part in job.recruiter_name.split()
            if len(part) > 1
        }
        if greeted.lower() not in known:
            issues.append(
                f"Greeting addresses '{greeted}' but the supplied recipient name is "
                f"'{job.recruiter_name.strip()}'."
            )

    if job.company_name and job.company_name.lower() not in lower:
        issues.append("The email never names the company it is addressed to.")

    if analysis and analysis.role:
        role_lower = analysis.role.lower()
        if role_lower not in lower:
            issues.append("The email never mentions the role it is applying for.")

    specificity_terms: set[str] = set()
    if analysis:
        for term in analysis.keywords + analysis.required_skills + analysis.preferred_skills + analysis.technologies:
            t = term.strip().lower()
            if len(t) >= 3:
                specificity_terms.add(t)
    if research:
        for term in research.relevant_technology + [research.main_product, research.what_they_do]:
            if isinstance(term, str):
                t = term.strip().lower()
                if len(t) >= 3:
                    specificity_terms.add(t)

    if specificity_terms:
        body_tokens = set(re.findall(r"[a-z0-9+#.\-]+", lower))
        if not body_tokens.intersection(specificity_terms):
            issues.append(
                "The email contains no specific reference to the company's technologies, "
                "products, or job requirements — it reads like a generic template."
            )

    return issues


def _approval_rule(critique: EmailCritique, deterministic_issues: list[str]) -> bool:
    if deterministic_issues:
        return False
    if critique.unsupported_claims:
        return False
    if critique.factual_accuracy_score < 8 or critique.hallucination_risk_score < 8:
        return False
    threshold = settings.critic_approval_threshold
    other = [
        critique.personalization_score,
        critique.relevance_score,
        critique.conciseness_score,
        critique.naturalness_score,
        critique.genericness_score,
    ]
    return all(s >= threshold for s in other)
