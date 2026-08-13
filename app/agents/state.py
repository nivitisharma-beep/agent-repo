"""Typed state shared across LangGraph nodes.

Each row of the Excel file gets its OWN state dict. Nothing is module-global
and nothing is mutated in place across rows, which is what guarantees one
company's context can never leak into another company's email.
"""

from __future__ import annotations

from typing import List, Optional, TypedDict


class ApplicationState(TypedDict, total=False):
    # --- inputs (set before invoke) ---
    candidate_profile: dict     # CandidateProfile.model_dump()
    resume_text: str
    job_data: dict              # JobInput.model_dump()

    # --- node outputs ---
    company_research: dict      # CompanyResearch.model_dump()
    job_analysis: dict          # JobAnalysis.model_dump()
    match_analysis: dict        # MatchAnalysis.model_dump()
    email_draft: dict           # EmailDraft.model_dump()
    critique: dict              # EmailCritique.model_dump()

    # --- control ---
    revision_count: int
    max_revisions: int
    errors: List[str]
    warnings: List[str]
    status: str
