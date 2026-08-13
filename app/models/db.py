"""SQLAlchemy ORM models (SQLite for MVP, Postgres-ready).

Design notes:
  * No SQLite-only column types are used, so the same models work on Postgres
    by changing DATABASE_URL only.
  * Structured payloads are stored as JSON text columns, keeping the schema
    stable while the Pydantic models evolve.
  * `Resume` is a separate table with a `label`, so multiple resume versions
    ("AI/ML", "SDE", ...) can be added later without a migration.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    """Timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class CandidateProfileRow(Base):
    __tablename__ = "candidate_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(120), default="Default")
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    profile_json: Mapped[str] = mapped_column(Text, default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    resumes: Mapped[list["ResumeRow"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )
    applications: Mapped[list["ApplicationRow"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )

    @property
    def profile_data(self) -> dict[str, Any]:
        try:
            return json.loads(self.profile_json or "{}")
        except json.JSONDecodeError:
            return {}


class ResumeRow(Base):
    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id"))
    label: Mapped[str] = mapped_column(String(120), default="Default")
    filename: Mapped[str] = mapped_column(String(300), default="")
    mimetype: Mapped[str] = mapped_column(String(120), default="")
    file_path: Mapped[str] = mapped_column(String(600), default="")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    profile: Mapped[CandidateProfileRow] = relationship(back_populates="resumes")


class ApplicationRow(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id"))
    batch_id: Mapped[str] = mapped_column(String(64), default="", index=True)

    company: Mapped[str] = mapped_column(String(300), default="")
    role: Mapped[str] = mapped_column(String(300), default="")
    role_inferred: Mapped[bool] = mapped_column(Boolean, default=False)
    recipient_email: Mapped[str] = mapped_column(String(300), default="")
    recipient_name: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str] = mapped_column(String(200), default="")

    job_description: Mapped[str] = mapped_column(Text, default="")
    company_description: Mapped[str] = mapped_column(Text, default="")
    company_url: Mapped[str] = mapped_column(String(600), default="")
    job_url: Mapped[str] = mapped_column(String(600), default="")

    match_score: Mapped[float] = mapped_column(Float, default=0.0)
    job_analysis_json: Mapped[str] = mapped_column(Text, default="{}")
    company_research_json: Mapped[str] = mapped_column(Text, default="{}")
    match_json: Mapped[str] = mapped_column(Text, default="{}")
    critique_json: Mapped[str] = mapped_column(Text, default="{}")

    status: Mapped[str] = mapped_column(String(40), default="Pending", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    profile: Mapped[CandidateProfileRow] = relationship(back_populates="applications")
    email_draft: Mapped[Optional["EmailDraftRow"]] = relationship(
        back_populates="application", cascade="all, delete-orphan", uselist=False
    )


class EmailDraftRow(Base):
    __tablename__ = "email_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), unique=True)
    subject: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    revision_count: Mapped[int] = mapped_column(Integer, default=0)
    gmail_draft_id: Mapped[str] = mapped_column(String(120), default="")
    gmail_status: Mapped[str] = mapped_column(String(60), default="Not created")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    application: Mapped[ApplicationRow] = relationship(back_populates="email_draft")


class OAuthCredentialRow(Base):
    """Stores the Google refresh/access token JSON. Never a password."""

    __tablename__ = "oauth_credentials"
    __table_args__ = (UniqueConstraint("provider", "account", name="uq_provider_account"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), default="google")
    account: Mapped[str] = mapped_column(String(200), default="default")
    token_json: Mapped[str] = mapped_column(Text, default="")
    scopes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
