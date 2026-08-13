"""Structured candidate profile.

After the initial resume parse, *nothing* downstream reads raw resume text as
its primary source — everything works off this validated structure.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class Education(BaseModel):
    institution: str = ""
    degree: str = ""
    field: str = ""
    start_date: str = ""
    end_date: str = ""
    cgpa_or_score: str = ""


class Experience(BaseModel):
    company: str = ""
    role: str = ""
    start_date: str = ""
    end_date: str = ""
    description: str = ""
    technologies: List[str] = Field(default_factory=list)
    achievements: List[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str = ""
    description: str = ""
    technologies: List[str] = Field(default_factory=list)
    achievements: List[str] = Field(default_factory=list)
    links: List[str] = Field(default_factory=list)


class Skills(BaseModel):
    programming_languages: List[str] = Field(default_factory=list)
    frameworks: List[str] = Field(default_factory=list)
    libraries: List[str] = Field(default_factory=list)
    databases: List[str] = Field(default_factory=list)
    ai_ml: List[str] = Field(default_factory=list)
    tools: List[str] = Field(default_factory=list)
    other: List[str] = Field(default_factory=list)

    def flat(self) -> List[str]:
        out: List[str] = []
        for bucket in self.model_dump().values():
            out.extend(bucket)
        # de-duplicate, preserve order
        seen, uniq = set(), []
        for s in out:
            key = s.strip().lower()
            if key and key not in seen:
                seen.add(key)
                uniq.append(s.strip())
        return uniq


class Certification(BaseModel):
    name: str = ""
    issuer: str = ""
    date: str = ""


class CandidateProfile(BaseModel):
    """The single source of truth about the candidate."""

    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""

    education: List[Education] = Field(default_factory=list)
    experience: List[Experience] = Field(default_factory=list)
    projects: List[Project] = Field(default_factory=list)
    skills: Skills = Field(default_factory=Skills)

    achievements: List[str] = Field(default_factory=list)
    certifications: List[Certification] = Field(default_factory=list)
    extracurriculars: List[str] = Field(default_factory=list)
    positions_of_responsibility: List[str] = Field(default_factory=list)

    preferred_roles: List[str] = Field(default_factory=list)
    preferred_locations: List[str] = Field(default_factory=list)

    # ---------------------------------------------------------------- helpers
    def is_usable(self) -> bool:
        """Minimum viable profile: a name plus at least one substantive item."""
        return bool(self.name.strip()) and bool(
            self.experience or self.projects or self.skills.flat() or self.education
        )

    def missing_core_fields(self) -> List[str]:
        missing = []
        if not self.name.strip():
            missing.append("name")
        if not self.email.strip():
            missing.append("email")
        if not (self.experience or self.projects):
            missing.append("experience or projects")
        if not self.skills.flat():
            missing.append("skills")
        return missing

    def to_prompt_block(self) -> str:
        """Compact, deterministic text rendering handed to the LLM.

        Kept explicit rather than dumping raw JSON so the model sees clean
        labelled facts and is less likely to blend fields together.
        """
        lines: List[str] = []
        lines.append(f"NAME: {self.name}")
        if self.email:
            lines.append(f"EMAIL: {self.email}")
        if self.location:
            lines.append(f"LOCATION: {self.location}")
        for label, val in (
            ("LINKEDIN", self.linkedin),
            ("GITHUB", self.github),
            ("PORTFOLIO", self.portfolio),
        ):
            if val:
                lines.append(f"{label}: {val}")

        if self.education:
            lines.append("\nEDUCATION:")
            for e in self.education:
                bits = [b for b in [e.degree, e.field, e.institution] if b]
                span = " – ".join([b for b in [e.start_date, e.end_date] if b])
                score = f" (score: {e.cgpa_or_score})" if e.cgpa_or_score else ""
                lines.append(f"- {', '.join(bits)}{score}{(' [' + span + ']') if span else ''}")

        if self.experience:
            lines.append("\nEXPERIENCE:")
            for x in self.experience:
                span = " – ".join([b for b in [x.start_date, x.end_date] if b])
                lines.append(f"- {x.role} at {x.company}{(' [' + span + ']') if span else ''}")
                if x.description:
                    lines.append(f"  summary: {x.description}")
                if x.technologies:
                    lines.append(f"  technologies: {', '.join(x.technologies)}")
                for a in x.achievements:
                    lines.append(f"  achievement: {a}")

        if self.projects:
            lines.append("\nPROJECTS:")
            for p in self.projects:
                lines.append(f"- {p.name}")
                if p.description:
                    lines.append(f"  summary: {p.description}")
                if p.technologies:
                    lines.append(f"  technologies: {', '.join(p.technologies)}")
                for a in p.achievements:
                    lines.append(f"  achievement: {a}")
                if p.links:
                    lines.append(f"  links: {', '.join(p.links)}")

        flat = self.skills.flat()
        if flat:
            lines.append("\nSKILLS: " + ", ".join(flat))

        if self.achievements:
            lines.append("\nACHIEVEMENTS:")
            lines.extend(f"- {a}" for a in self.achievements)

        if self.certifications:
            lines.append("\nCERTIFICATIONS:")
            for c in self.certifications:
                bits = [b for b in [c.name, c.issuer, c.date] if b]
                lines.append(f"- {', '.join(bits)}")

        if self.positions_of_responsibility:
            lines.append("\nPOSITIONS OF RESPONSIBILITY:")
            lines.extend(f"- {p}" for p in self.positions_of_responsibility)

        if self.extracurriculars:
            lines.append("\nEXTRACURRICULARS:")
            lines.extend(f"- {p}" for p in self.extracurriculars)

        return "\n".join(lines)
