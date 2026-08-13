"""JobAnalyzer node — turns a raw JD into structured requirements."""

from __future__ import annotations

import logging

from app.agents.state import ApplicationState
from app.config import load_prompt, settings
from app.models.schemas import JobAnalysis, JobInput
from app.services.llm import LLMError, get_llm
from app.services.profile_extractor import extract_job_title

logger = logging.getLogger(__name__)



def job_analyzer_node(state: ApplicationState) -> dict:
    job = JobInput.model_validate(state["job_data"])
    llm = get_llm()

    # Infer the job title when the sheet did not provide one.
    job_data_update = dict(state["job_data"])
    if not job.job_title.strip():
        title, inferred = extract_job_title(job.job_description, llm)
        if title:
            job.job_title = title
            job_data_update["job_title"] = title
            job_data_update["job_title_inferred"] = inferred

    system = load_prompt("job_analyzer")
    user = (
        f"COMPANY NAME: {job.company_name}\n"
        f"JOB TITLE (may be inferred, may be blank): {job.job_title or '(unknown)'}\n"
        f"LOCATION: {job.location or '(not specified)'}\n\n"
        f"JOB DESCRIPTION:\n\"\"\"\n{job.job_description[: settings.job_description_chars]}\n\"\"\"\n\n"
        f"COMPANY DESCRIPTION (user-provided):\n\"\"\"\n"
        f"{job.company_description[:4000] or '(none provided)'}\n\"\"\"\n\n"
        "Analyse this job posting."
    )

    try:
        analysis = llm.structured(system, user, JobAnalysis, temperature=0.1)
    except LLMError as exc:
        logger.error("JobAnalyzer failed for %s: %s", job.company_name, exc)
        return {
            "job_data": job_data_update,
            "errors": list(state.get("errors", [])) + [f"Job analysis failed: {exc}"],
            "status": "Failed",
        }

    if not analysis.role:
        analysis.role = job.job_title or ""

    return {
        "job_data": job_data_update,
        "job_analysis": analysis.model_dump(),
        "status": "Processing",
    }
