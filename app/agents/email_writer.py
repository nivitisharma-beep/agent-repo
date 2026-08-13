"""EmailWriter node.

Runs twice in the graph's control flow: first as the initial draft, then again
(with critic feedback injected) whenever the critic rejects the draft.
"""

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
    MatchAnalysis,
)
from app.services.llm import LLMError, get_llm

logger = logging.getLogger(__name__)



def email_writer_node(state: ApplicationState) -> dict:
    profile = CandidateProfile.model_validate(state["candidate_profile"])
    job = JobInput.model_validate(state["job_data"])
    analysis = JobAnalysis.model_validate(state.get("job_analysis") or {})
    research = CompanyResearch.model_validate(state.get("company_research") or {})
    match = MatchAnalysis.model_validate(state.get("match_analysis") or {})

    revision = int(state.get("revision_count", 0))
    critique_data = state.get("critique")
    is_revision = revision > 0 and critique_data

    system = _render_writer_prompt()
    user = _build_user_prompt(profile, job, analysis, research, match, state)

    if is_revision:
        critique = EmailCritique.model_validate(critique_data)
        previous = EmailDraft.model_validate(state.get("email_draft") or {})
        user += _revision_block(previous, critique)

    try:
        draft = get_llm().structured(system, user, EmailDraft, temperature=0.5 if not is_revision else 0.3)
    except LLMError as exc:
        logger.error("EmailWriter failed for %s: %s", job.company_name, exc)
        return {
            "errors": list(state.get("errors", [])) + [f"Email generation failed: {exc}"],
            "status": "Failed",
        }

    draft = _postprocess(draft, profile, analysis, job)
    return {"email_draft": draft.model_dump()}


# ---------------------------------------------------------------------------
def _render_writer_prompt() -> str:
    """Fill only the word-count placeholders; leave the {role}/{name} guidance
    in the prompt as literal instructions for the model."""
    raw = load_prompt("email_writer")
    return raw.replace("{min_words}", str(settings.email_min_words)).replace(
        "{max_words}", str(settings.email_max_words)
    )


def _build_user_prompt(
    profile: CandidateProfile,
    job: JobInput,
    analysis: JobAnalysis,
    research: CompanyResearch,
    match: MatchAnalysis,
    state: ApplicationState,
) -> str:
    resume_text = (state.get("resume_text") or "")[: settings.resume_snippet_chars]

    if research.grounded:
        company_block = (
            f"What they do: {research.what_they_do or '(not stated)'}\n"
            f"Main product: {research.main_product or '(not stated)'}\n"
            f"Relevant technology: {', '.join(research.relevant_technology) or '(not stated)'}\n"
            f"Recent developments: {'; '.join(research.recent_developments) or '(none stated)'}\n"
            f"Team/product context: {research.team_or_product_context or '(not stated)'}\n"
            f"Relevance note: {research.why_candidate_is_relevant or '(not stated)'}\n"
            f"Sources: {', '.join(research.sources) or '(none)'}"
        )
    else:
        company_block = (
            "NOT GROUNDED — no verified company information is available.\n"
            "You must NOT make any claim about this company beyond what the job "
            "description itself states. Do not praise the company."
        )

    if job.recruiter_name.strip():
        first = job.recipient_first_name or job.recruiter_name.strip()
        greeting_rule = (
            f"RECIPIENT NAME: {job.recruiter_name.strip()}\n"
            f"Open the email with 'Hi {first},' — use the first name only. "
            "Do not use their surname, a title, or 'Dear'."
        )
    else:
        greeting_rule = (
            "No recipient name is known. Open with 'Hi there,' — "
            "do NOT guess or invent a name."
        )

    return (
        f"CANDIDATE PROFILE (the ONLY source of facts about the candidate):\n"
        f"{profile.to_prompt_block()}\n\n"
        "----------------------------------------\n"
        f"ORIGINAL RESUME TEXT (for wording fidelity only, do not add facts beyond it):\n"
        f"\"\"\"\n{resume_text}\n\"\"\"\n\n"
        "----------------------------------------\n"
        f"TARGET COMPANY: {job.company_name}\n"
        f"TARGET ROLE: {analysis.role or job.job_title or '(unspecified)'}\n"
        f"RECIPIENT EMAIL: {job.recruiter_email or 'Not specified'}\n"
        f"{greeting_rule}\n\n"
        f"JOB REQUIREMENTS:\n"
        f"- Required: {', '.join(analysis.required_skills) or '(none listed)'}\n"
        f"- Preferred: {', '.join(analysis.preferred_skills) or '(none listed)'}\n"
        f"- Responsibilities: {'; '.join(analysis.responsibilities) or '(none listed)'}\n"
        f"- Personalization hooks (verified): "
        f"{'; '.join(analysis.personalization_opportunities) or '(none)'}\n\n"
        f"COMPANY RESEARCH:\n{company_block}\n\n"
        f"MATCH ANALYSIS (use this to choose what to highlight):\n"
        f"- Match score: {match.match_score}/100\n"
        f"- Strong matches: {', '.join(match.strong_matches) or '(none)'}\n"
        f"- Relevant experience: {'; '.join(match.relevant_experience) or '(none)'}\n"
        f"- Relevant projects: {'; '.join(match.relevant_projects) or '(none)'}\n"
        f"- Points to highlight: {'; '.join(match.recommended_points_to_highlight) or '(none)'}\n"
        f"- Known gaps (do NOT claim these): "
        f"{', '.join(match.missing_requirements) or '(none)'}\n\n"
        f"EXTRA CONTEXT FROM USER: {job.additional_context or '(none)'}\n\n"
        "Write the application email now."
    )


def _revision_block(previous: EmailDraft, critique: EmailCritique) -> str:
    issues = "\n".join(f"- {i}" for i in critique.issues) or "- (none listed)"
    unsupported = "\n".join(f"- {c}" for c in critique.unsupported_claims) or "- (none)"
    changes = "\n".join(f"- {c}" for c in critique.suggested_changes) or "- (none listed)"
    return (
        "\n\n========================================\n"
        "REVISION REQUEST — your previous draft was rejected by review.\n\n"
        f"PREVIOUS SUBJECT: {previous.subject}\n"
        f"PREVIOUS BODY:\n\"\"\"\n{previous.body}\n\"\"\"\n\n"
        f"SCORES: {critique.scores()}\n\n"
        f"ISSUES TO FIX:\n{issues}\n\n"
        f"UNSUPPORTED CLAIMS — REMOVE THESE ENTIRELY:\n{unsupported}\n\n"
        f"REQUIRED CHANGES:\n{changes}\n\n"
        "Rewrite the email addressing every point. Do not simply reword — make the "
        "substantive changes requested. Keep everything that was already working."
    )


def _postprocess(
    draft: EmailDraft, profile: CandidateProfile, analysis: JobAnalysis, job: JobInput
) -> EmailDraft:
    """Deterministic clean-up the model shouldn't be trusted to do."""
    body = (draft.body or "").strip()

    body = re.sub(r"<environment_details>.*?</environment_details>", "", body, flags=re.DOTALL).strip()

    if body.lower().startswith("subject:"):
        parts = body.split("\n", 1)
        body = parts[1].strip() if len(parts) > 1 else ""
    draft.body = body

    subject = (draft.subject or "").strip().strip('"')
    if not subject:
        role = analysis.role or job.job_title or "the role"
        subject = f"Application for {role}"
        if profile.name:
            subject += f" – {profile.name}"
    draft.subject = subject[:120]
    return draft
