"""Turn raw resume text into a validated CandidateProfile.

Runs once, at onboarding. Every later application reuses the stored profile,
which is what keeps bulk processing cheap.
"""

from __future__ import annotations

import logging
import re

from app.config import load_prompt
from app.models.candidate import CandidateProfile
from app.services.llm import LLMClient, LLMError, get_llm

logger = logging.getLogger(__name__)

# Resumes are short; this cap only guards against pathological inputs.
MAX_RESUME_CHARS = 24_000

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3}\)?[\s.-]?)?\d{3}[\s.-]?\d{4}")
URL_RES = {
    "linkedin": re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/[^\s,;)]+", re.I),
    "github": re.compile(r"(?:https?://)?(?:www\.)?github\.com/[^\s,;)]+", re.I),
}


def extract_profile(resume_text: str, llm: LLMClient | None = None) -> CandidateProfile:
    """Parse resume text into a CandidateProfile via the LLM, then backfill
    contact details deterministically with regex (cheaper and more reliable
    than trusting the model for exact strings)."""
    if not resume_text or not resume_text.strip():
        raise LLMError("Cannot extract a profile from empty resume text.")

    client = llm or get_llm()
    text = resume_text[:MAX_RESUME_CHARS]

    system = load_prompt("resume_parser")
    user = f"RESUME TEXT:\n\"\"\"\n{text}\n\"\"\"\n\nExtract the structured candidate profile."

    profile = client.structured(system, user, CandidateProfile, temperature=0.0)
    return _backfill_contacts(profile, text)


def _backfill_contacts(profile: CandidateProfile, text: str) -> CandidateProfile:
    """Fill blank contact fields from the raw text; never overwrite the model's
    value if it already found something, and never invent a value."""
    if not profile.email:
        m = EMAIL_RE.search(text)
        if m:
            profile.email = m.group(0).strip().rstrip(".,;")

    if not profile.phone:
        m = PHONE_RE.search(text)
        if m and len(re.sub(r"\D", "", m.group(0))) >= 10:
            profile.phone = m.group(0).strip()

    for field, pattern in URL_RES.items():
        if not getattr(profile, field):
            m = pattern.search(text)
            if m:
                url = m.group(0).strip().rstrip(".,;)")
                if not url.startswith("http"):
                    url = "https://" + url
                setattr(profile, field, url)

    return profile


def extract_job_title(job_description: str, llm: LLMClient | None = None) -> tuple[str, bool]:
    """Infer a job title from a JD. Returns (title, inferred_flag)."""
    from app.models.schemas import ExtractedTitle

    if not job_description.strip():
        return "", False

    client = llm or get_llm()
    system = load_prompt("job_title_extractor")
    user = f"JOB DESCRIPTION:\n\"\"\"\n{job_description[:8000]}\n\"\"\""
    try:
        result = client.structured(system, user, ExtractedTitle, temperature=0.0)
        return result.job_title.strip(), True
    except LLMError as exc:
        logger.warning("Job title extraction failed: %s", exc)
        return "", False
