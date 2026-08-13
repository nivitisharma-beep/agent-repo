"""CompanyResearcher node.

Priority order for company context:
  1. The user-supplied Company Description (authoritative, free, always used)
  2. The job description itself
  3. Fetched page text — only if ENABLE_WEB_RESEARCH is on AND a URL was given

If none of those yield anything, the node returns a research object with
`grounded=False` and empty fields. That is a valid outcome: the EmailWriter is
instructed to skip company-specific praise rather than invent it.
"""

from __future__ import annotations

import logging

from app.agents.state import ApplicationState
from app.config import load_prompt
from app.models.schemas import CompanyResearch, JobInput
from app.services.company_research import gather_web_context
from app.services.llm import LLMError, get_llm

logger = logging.getLogger(__name__)


def company_researcher_node(state: ApplicationState) -> dict:
    job = JobInput.model_validate(state["job_data"])
    warnings = list(state.get("warnings", []))

    web_text, web_sources, web_errors = gather_web_context(job.company_url, job.job_url)
    for err in web_errors:
        warnings.append(f"Web research skipped — {err}")

    has_context = bool(job.company_description.strip() or web_text.strip())

    if not has_context:
        warnings.append(
            f"No company description or reachable URL for {job.company_name}; "
            "the email will avoid company-specific claims."
        )
        research = CompanyResearch(company_name=job.company_name, grounded=False)
        return {"company_research": research.model_dump(), "warnings": warnings}

    sources = []
    if job.company_description.strip():
        sources.append("user-provided company description")
    sources.extend(web_sources)

    system = load_prompt("company_researcher")
    user = (
        f"COMPANY NAME: {job.company_name}\n\n"
        f"USER-PROVIDED COMPANY DESCRIPTION (authoritative):\n\"\"\"\n"
        f"{job.company_description[:6000] or '(none provided)'}\n\"\"\"\n\n"
        f"JOB DESCRIPTION:\n\"\"\"\n{job.job_description[:6000]}\n\"\"\"\n\n"
        f"FETCHED WEB CONTENT:\n\"\"\"\n{web_text or '(none fetched)'}\n\"\"\"\n\n"
        f"ADDITIONAL USER CONTEXT:\n{job.additional_context or '(none)'}\n\n"
        "Produce grounded company notes using ONLY the text above."
    )

    try:
        research = llm_research(system, user)
    except LLMError as exc:
        logger.warning("CompanyResearcher failed for %s: %s", job.company_name, exc)
        warnings.append(f"Company research failed, continuing without it: {exc}")
        research = CompanyResearch(company_name=job.company_name, grounded=False)
        return {"company_research": research.model_dump(), "warnings": warnings}

    research.company_name = research.company_name or job.company_name
    research.grounded = True
    if not research.sources:
        research.sources = sources

    return {"company_research": research.model_dump(), "warnings": warnings}


def llm_research(system: str, user: str) -> CompanyResearch:
    return get_llm().structured(system, user, CompanyResearch, temperature=0.1)
