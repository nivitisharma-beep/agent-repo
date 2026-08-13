"""ResumeMatcher node — explainable candidate/job fit scoring."""

from __future__ import annotations

import logging

from app.agents.state import ApplicationState
from app.config import load_prompt
from app.models.candidate import CandidateProfile
from app.models.schemas import JobAnalysis, JobInput, MatchAnalysis
from app.services.llm import LLMError, get_llm

logger = logging.getLogger(__name__)


def resume_matcher_node(state: ApplicationState) -> dict:
    profile = CandidateProfile.model_validate(state["candidate_profile"])
    job = JobInput.model_validate(state["job_data"])
    analysis = JobAnalysis.model_validate(state.get("job_analysis") or {})

    system = load_prompt("resume_matcher")
    user = (
        "CANDIDATE PROFILE:\n"
        f"{profile.to_prompt_block()}\n\n"
        "----------------------------------------\n"
        f"TARGET ROLE: {analysis.role or job.job_title or '(unspecified)'}\n"
        f"COMPANY: {job.company_name}\n"
        f"DOMAIN: {analysis.domain or '(unspecified)'}\n\n"
        f"REQUIRED SKILLS: {', '.join(analysis.required_skills) or '(none listed)'}\n"
        f"PREFERRED SKILLS: {', '.join(analysis.preferred_skills) or '(none listed)'}\n"
        f"TECHNOLOGIES: {', '.join(analysis.technologies) or '(none listed)'}\n"
        f"EXPERIENCE REQUIREMENTS: {'; '.join(analysis.experience_requirements) or '(none listed)'}\n"
        f"EDUCATION REQUIREMENTS: {'; '.join(analysis.education_requirements) or '(none listed)'}\n"
        f"RESPONSIBILITIES: {'; '.join(analysis.responsibilities) or '(none listed)'}\n\n"
        "Assess the fit honestly and strictly."
    )

    try:
        match = get_llm().structured(system, user, MatchAnalysis, temperature=0.1)
    except LLMError as exc:
        logger.error("ResumeMatcher failed for %s: %s", job.company_name, exc)
        return {
            "errors": list(state.get("errors", [])) + [f"Resume matching failed: {exc}"],
            "status": "Failed",
        }

    match = _reconcile(match)
    return {"match_analysis": match.model_dump()}


def _reconcile(match: MatchAnalysis) -> MatchAnalysis:
    """Keep the summary lists consistent with the detailed breakdown, so the UI
    and the email writer never see contradictory data."""
    if not match.skill_breakdown:
        return match

    strong = [s.skill for s in match.skill_breakdown if s.level == "strong"]
    partial = [s.skill for s in match.skill_breakdown if s.level == "partial"]
    missing = [s.skill for s in match.skill_breakdown if s.level == "missing"]

    match.strong_matches = strong or match.strong_matches
    match.partial_matches = partial or match.partial_matches
    match.missing_requirements = missing or match.missing_requirements
    return match
