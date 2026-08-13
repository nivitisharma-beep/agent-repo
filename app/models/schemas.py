"""Structured outputs for every agent node, plus the job input model.

Each LLM call is validated against one of these — no ad-hoc text parsing.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------
class JobInput(BaseModel):
    """One job application request (from the Excel sheet or the quick form)."""

    company_name: str
    job_description: str
    company_description: str = ""
    job_title: str = ""
    recruiter_email: str = ""
    recruiter_name: str = ""
    company_url: str = ""
    job_url: str = ""
    location: str = ""
    additional_context: str = ""

    # Internal bookkeeping: was job_title given by the user or inferred by LLM?
    job_title_inferred: bool = False
    source_row: Optional[int] = None

    def dedupe_key(self) -> str:
        return f"{self.company_name.strip().lower()}||{(self.job_title or '').strip().lower()}"

    @property
    def recipient_first_name(self) -> str:
        """First name for the greeting — 'Hi Priya,' reads better than 'Hi Priya Sharma,'.

        Returns "" when the stored value isn't a usable given name, so the
        writer falls back to a neutral greeting rather than guessing.
        """
        name = self.recruiter_name.strip()
        if not name:
            return ""
        first = name.split()[0].strip(".,")
        cleaned = first.replace("-", "").replace("'", "")
        if len(first) < 2 or not cleaned.isalpha():
            return ""
        return first


# --------------------------------------------------------------------------
# Node outputs
# --------------------------------------------------------------------------
class JobAnalysis(BaseModel):
    role: str = ""
    required_skills: List[str] = Field(default_factory=list)
    preferred_skills: List[str] = Field(default_factory=list)
    responsibilities: List[str] = Field(default_factory=list)
    technologies: List[str] = Field(default_factory=list)
    experience_requirements: List[str] = Field(default_factory=list)
    education_requirements: List[str] = Field(default_factory=list)
    domain: str = ""
    keywords: List[str] = Field(default_factory=list)
    personalization_opportunities: List[str] = Field(default_factory=list)


class CompanyResearch(BaseModel):
    company_name: str = ""
    what_they_do: str = ""
    main_product: str = ""
    relevant_technology: List[str] = Field(default_factory=list)
    recent_developments: List[str] = Field(default_factory=list)
    team_or_product_context: str = ""
    why_candidate_is_relevant: str = ""
    # Provenance matters: the email writer is only allowed to cite grounded facts.
    sources: List[str] = Field(default_factory=list)
    grounded: bool = False


class SkillMatch(BaseModel):
    skill: str
    level: str = "missing"  # strong | partial | missing
    evidence: str = ""

    @field_validator("level")
    @classmethod
    def _norm(cls, v: str) -> str:
        v = (v or "").strip().lower()
        return v if v in {"strong", "partial", "missing"} else "missing"


class MatchAnalysis(BaseModel):
    match_score: int = 0
    skill_breakdown: List[SkillMatch] = Field(default_factory=list)
    strong_matches: List[str] = Field(default_factory=list)
    partial_matches: List[str] = Field(default_factory=list)
    missing_requirements: List[str] = Field(default_factory=list)
    relevant_experience: List[str] = Field(default_factory=list)
    relevant_projects: List[str] = Field(default_factory=list)
    recommended_points_to_highlight: List[str] = Field(default_factory=list)
    score_rationale: str = ""

    @field_validator("match_score")
    @classmethod
    def _clamp(cls, v: int) -> int:
        try:
            v = int(v)
        except (TypeError, ValueError):
            return 0
        return max(0, min(100, v))


class EmailDraft(BaseModel):
    subject: str = ""
    body: str = ""

    @property
    def word_count(self) -> int:
        return len(self.body.split())


class EmailCritique(BaseModel):
    approved: bool = False
    personalization_score: int = 0
    relevance_score: int = 0
    conciseness_score: int = 0
    naturalness_score: int = 0
    factual_accuracy_score: int = 0
    genericness_score: int = 0        # higher = LESS generic
    hallucination_risk_score: int = 0  # higher = LOWER risk
    issues: List[str] = Field(default_factory=list)
    unsupported_claims: List[str] = Field(default_factory=list)
    suggested_changes: List[str] = Field(default_factory=list)

    @field_validator(
        "personalization_score",
        "relevance_score",
        "conciseness_score",
        "naturalness_score",
        "factual_accuracy_score",
        "genericness_score",
        "hallucination_risk_score",
        mode="before",
    )
    @classmethod
    def _clamp10(cls, v):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return 0
        return max(0, min(10, v))

    def scores(self) -> dict:
        return {
            "Personalization": self.personalization_score,
            "Relevance": self.relevance_score,
            "Conciseness": self.conciseness_score,
            "Naturalness": self.naturalness_score,
            "Factual accuracy": self.factual_accuracy_score,
            "Non-genericness": self.genericness_score,
            "Hallucination safety": self.hallucination_risk_score,
        }

    def min_score(self) -> int:
        return min(self.scores().values()) if self.scores() else 0

    def average(self) -> float:
        vals = list(self.scores().values())
        return round(sum(vals) / len(vals), 1) if vals else 0.0


class ExtractedTitle(BaseModel):
    """Used when the Excel sheet has no Job Title column."""

    job_title: str = ""


# --------------------------------------------------------------------------
# Result envelope for one processed application
# --------------------------------------------------------------------------
class ApplicationResult(BaseModel):
    job: JobInput
    job_analysis: Optional[JobAnalysis] = None
    company_research: Optional[CompanyResearch] = None
    match: Optional[MatchAnalysis] = None
    email: Optional[EmailDraft] = None
    critique: Optional[EmailCritique] = None
    revision_count: int = 0
    status: str = "Pending"
    error: str = ""
    db_id: Optional[int] = None

    @property
    def match_score(self) -> int:
        return self.match.match_score if self.match else 0
