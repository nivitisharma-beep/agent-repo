"""LangGraph workflow.

    START
      ↓
    analyze_job
      ↓
    research_company
      ↓
    match_resume
      ↓
    write_email  ←──────────┐
      ↓                     │ (revise, bounded by MAX_REVISIONS)
    critique_email ─────────┘
      ↓ (approved / budget exhausted)
     END

Failures short-circuit to END with status="Failed" so one bad row never kills a
batch and never leaves a half-built email in the tracker.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from langgraph.graph import END, START, StateGraph

from app.agents.company_researcher import company_researcher_node
from app.agents.email_critic import email_critic_node
from app.agents.email_writer import email_writer_node
from app.agents.job_analyzer import job_analyzer_node
from app.agents.resume_matcher import resume_matcher_node
from app.agents.state import ApplicationState
from app.config import settings
from app.models.candidate import CandidateProfile
from app.models.schemas import (
    ApplicationResult,
    CompanyResearch,
    EmailCritique,
    EmailDraft,
    JobAnalysis,
    JobInput,
    MatchAnalysis,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
def _after_node(state: ApplicationState) -> str:
    """Stop the pipeline as soon as a node reports failure."""
    return "failed" if state.get("status") == "Failed" else "continue"


def _after_critique(state: ApplicationState) -> str:
    if state.get("status") == "Failed":
        return "end"

    critique_data = state.get("critique") or {}
    try:
        critique = EmailCritique.model_validate(critique_data)
    except Exception:
        return "end"

    if critique.approved:
        return "end"

    revisions = int(state.get("revision_count", 0))
    max_revisions = int(state.get("max_revisions", settings.max_revisions))
    if revisions >= max_revisions:
        logger.info("Revision budget exhausted; returning last draft for manual review.")
        return "end"
    return "revise"


def _increment_revision(state: ApplicationState) -> dict:
    return {"revision_count": int(state.get("revision_count", 0)) + 1}


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------
def build_graph():
    builder = StateGraph(ApplicationState)

    builder.add_node("analyze_job", job_analyzer_node)
    builder.add_node("research_company", company_researcher_node)
    builder.add_node("match_resume", resume_matcher_node)
    builder.add_node("write_email", email_writer_node)
    builder.add_node("critique_email", email_critic_node)
    builder.add_node("prepare_revision", _increment_revision)

    builder.add_edge(START, "analyze_job")

    builder.add_conditional_edges(
        "analyze_job",
        _after_node,
        {"continue": "research_company", "failed": END},
    )
    # Company research never hard-fails; it degrades to grounded=False.
    builder.add_edge("research_company", "match_resume")
    builder.add_conditional_edges(
        "match_resume",
        _after_node,
        {"continue": "write_email", "failed": END},
    )
    builder.add_conditional_edges(
        "write_email",
        _after_node,
        {"continue": "critique_email", "failed": END},
    )
    builder.add_conditional_edges(
        "critique_email",
        _after_critique,
        {"revise": "prepare_revision", "end": END},
    )
    builder.add_edge("prepare_revision", "write_email")

    return builder.compile()


_graph = None
_lock = threading.Lock()


def get_graph():
    """Compiled graphs are stateless and safe to share across worker threads."""
    global _graph
    with _lock:
        if _graph is None:
            _graph = build_graph()
        return _graph


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def run_application(
    profile: CandidateProfile,
    job: JobInput,
    resume_text: str = "",
    max_revisions: Optional[int] = None,
) -> ApplicationResult:
    """Run the full pipeline for ONE job. Each call gets a fresh, isolated state."""
    initial: ApplicationState = {
        "candidate_profile": profile.model_dump(),
        "resume_text": resume_text or "",
        "job_data": job.model_dump(),
        "revision_count": 0,
        "max_revisions": settings.max_revisions if max_revisions is None else max_revisions,
        "errors": [],
        "warnings": [],
        "status": "Processing",
    }

    result = ApplicationResult(job=job, status="Processing")

    try:
        final: ApplicationState = get_graph().invoke(initial)
    except Exception as exc:
        logger.exception("Pipeline crashed for %s", job.company_name)
        result.status = "Failed"
        result.error = f"{type(exc).__name__}: {exc}"
        return result

    # The analyzer may have inferred the job title — carry it back.
    try:
        result.job = JobInput.model_validate(final.get("job_data") or job.model_dump())
    except Exception:
        result.job = job

    errors = final.get("errors") or []
    if errors:
        result.status = "Failed"
        result.error = " | ".join(errors)

    result.job_analysis = _safe(JobAnalysis, final.get("job_analysis"))
    result.company_research = _safe(CompanyResearch, final.get("company_research"))
    result.match = _safe(MatchAnalysis, final.get("match_analysis"))
    result.email = _safe(EmailDraft, final.get("email_draft"))
    result.critique = _safe(EmailCritique, final.get("critique"))
    result.revision_count = int(final.get("revision_count", 0))

    if result.status != "Failed":
        if result.email and result.email.body.strip():
            approved = result.critique.approved if result.critique else False
            result.status = "Generated" if approved else "Needs Review"
        else:
            result.status = "Failed"
            result.error = result.error or "No email was produced."

    warnings = final.get("warnings") or []
    if warnings and not result.error:
        result.error = ""  # warnings are not errors; surfaced separately in the UI
    return result


def _safe(model, data):
    if not data:
        return None
    try:
        return model.model_validate(data)
    except Exception:
        return None
