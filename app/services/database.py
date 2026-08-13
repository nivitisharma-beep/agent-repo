"""Database engine, session factory and a thin repository layer."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Iterator, Optional, Sequence

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models.candidate import CandidateProfile
from app.models.db import (
    ApplicationRow,
    Base,
    CandidateProfileRow,
    EmailDraftRow,
    OAuthCredentialRow,
    ResumeRow,
)
from app.models.schemas import ApplicationResult

_engine = None
_SessionFactory = None


def get_engine():
    global _engine
    if _engine is None:
        url = settings.sqlalchemy_url
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, echo=False, future=True, connect_args=connect_args)
    return _engine


def init_db() -> None:
    engine = get_engine()
    Base.metadata.create_all(engine)
    _apply_additive_migrations(engine)


# Columns added after the first release. `create_all` only creates missing
# *tables*, so an existing database needs these added explicitly. Additive
# only — nothing here drops or rewrites user data.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "applications": {"recipient_name": "VARCHAR(200) DEFAULT ''"},
}


def _apply_additive_migrations(engine) -> None:
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    for table, columns in _ADDED_COLUMNS.items():
        if table not in existing_tables:
            continue
        present = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name in present:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def get_session_factory():
    global _SessionFactory
    if _SessionFactory is None:
        _SessionFactory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _SessionFactory


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope. Commits on success, rolls back on exception."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------------------
def save_profile(profile: CandidateProfile, label: str = "Default") -> int:
    """Upsert the active profile with the given label. Returns its id."""
    with session_scope() as s:
        row = s.scalar(
            select(CandidateProfileRow).where(CandidateProfileRow.label == label)
        )
        if row is None:
            row = CandidateProfileRow(label=label)
            s.add(row)
        row.name = profile.name
        row.email = profile.email
        row.profile_json = profile.model_dump_json()
        row.is_active = True
        s.flush()
        return row.id


def get_active_profile() -> Optional[tuple[int, CandidateProfile]]:
    with session_scope() as s:
        row = s.scalar(
            select(CandidateProfileRow)
            .where(CandidateProfileRow.is_active.is_(True))
            .order_by(CandidateProfileRow.updated_at.desc())
        )
        if row is None:
            return None
        try:
            profile = CandidateProfile.model_validate_json(row.profile_json or "{}")
        except Exception:
            profile = CandidateProfile()
        return row.id, profile


def delete_profile(profile_id: int) -> None:
    with session_scope() as s:
        row = s.get(CandidateProfileRow, profile_id)
        if row:
            s.delete(row)


# ---------------------------------------------------------------------------
# Resume
# ---------------------------------------------------------------------------
def save_resume(
    profile_id: int,
    filename: str,
    mimetype: str,
    file_path: str,
    raw_text: str,
    label: str = "Default",
) -> int:
    with session_scope() as s:
        # Deactivate previous resumes with the same label.
        for old in s.scalars(
            select(ResumeRow).where(
                ResumeRow.profile_id == profile_id, ResumeRow.label == label
            )
        ):
            old.is_active = False
        row = ResumeRow(
            profile_id=profile_id,
            label=label,
            filename=filename,
            mimetype=mimetype,
            file_path=file_path,
            raw_text=raw_text,
            is_active=True,
        )
        s.add(row)
        s.flush()
        return row.id


def get_active_resume(profile_id: int) -> Optional[ResumeRow]:
    with session_scope() as s:
        return s.scalar(
            select(ResumeRow)
            .where(ResumeRow.profile_id == profile_id, ResumeRow.is_active.is_(True))
            .order_by(ResumeRow.created_at.desc())
        )


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
def save_application(profile_id: int, result: ApplicationResult, batch_id: str = "") -> int:
    """Persist (or update) one processed application plus its email draft."""
    with session_scope() as s:
        row = s.get(ApplicationRow, result.db_id) if result.db_id else None
        if row is None:
            row = ApplicationRow(profile_id=profile_id)
            s.add(row)

        job = result.job
        row.batch_id = batch_id or row.batch_id
        row.company = job.company_name
        row.role = job.job_title or (result.job_analysis.role if result.job_analysis else "")
        row.role_inferred = job.job_title_inferred
        row.recipient_email = job.recruiter_email
        row.recipient_name = job.recruiter_name
        row.location = job.location
        row.job_description = job.job_description
        row.company_description = job.company_description
        row.company_url = job.company_url
        row.job_url = job.job_url
        row.match_score = float(result.match_score)
        row.job_analysis_json = (
            result.job_analysis.model_dump_json() if result.job_analysis else "{}"
        )
        row.company_research_json = (
            result.company_research.model_dump_json() if result.company_research else "{}"
        )
        row.match_json = result.match.model_dump_json() if result.match else "{}"
        row.critique_json = result.critique.model_dump_json() if result.critique else "{}"
        row.status = result.status
        row.error = result.error
        s.flush()

        if result.email:
            draft = row.email_draft
            if draft is None:
                draft = EmailDraftRow(application_id=row.id)
                s.add(draft)
            draft.subject = result.email.subject
            draft.body = result.email.body
            draft.revision_count = result.revision_count
        s.flush()
        return row.id


def update_email_body(application_id: int, subject: str, body: str) -> None:
    with session_scope() as s:
        row = s.get(ApplicationRow, application_id)
        if row is None:
            return
        draft = row.email_draft
        if draft is None:
            draft = EmailDraftRow(application_id=row.id)
            s.add(draft)
        draft.subject = subject
        draft.body = body


def update_recipient(application_id: int, email: str, name: str | None = None) -> None:
    with session_scope() as s:
        row = s.get(ApplicationRow, application_id)
        if row:
            row.recipient_email = email
            if name is not None:
                row.recipient_name = name


def set_application_status(application_id: int, status: str, error: str = "") -> None:
    with session_scope() as s:
        row = s.get(ApplicationRow, application_id)
        if row:
            row.status = status
            row.error = error


def set_gmail_draft(application_id: int, draft_id: str, status: str) -> None:
    with session_scope() as s:
        row = s.get(ApplicationRow, application_id)
        if row is None:
            return
        draft = row.email_draft
        if draft is None:
            draft = EmailDraftRow(application_id=row.id)
            s.add(draft)
        draft.gmail_draft_id = draft_id
        draft.gmail_status = status
        if draft_id:
            row.status = "Draft Created"


def list_applications(profile_id: Optional[int] = None) -> list[dict]:
    """Return a plain-dict view so the UI never touches detached ORM objects."""
    with session_scope() as s:
        stmt = select(ApplicationRow).order_by(ApplicationRow.created_at.desc())
        if profile_id is not None:
            stmt = stmt.where(ApplicationRow.profile_id == profile_id)
        out = []
        for row in s.scalars(stmt):
            draft = row.email_draft
            out.append(
                {
                    "id": row.id,
                    "batch_id": row.batch_id,
                    "company": row.company,
                    "role": row.role,
                    "role_inferred": row.role_inferred,
                    "recipient_email": row.recipient_email,
                    "recipient_name": row.recipient_name or "",
                    "match_score": row.match_score,
                    "status": row.status,
                    "error": row.error,
                    "created_at": row.created_at,
                    "job_description": row.job_description,
                    "company_description": row.company_description,
                    "match_json": row.match_json,
                    "job_analysis_json": row.job_analysis_json,
                    "critique_json": row.critique_json,
                    "subject": draft.subject if draft else "",
                    "body": draft.body if draft else "",
                    "gmail_draft_id": draft.gmail_draft_id if draft else "",
                    "gmail_status": draft.gmail_status if draft else "Not created",
                }
            )
        return out


def get_application(application_id: int) -> Optional[dict]:
    for a in list_applications():
        if a["id"] == application_id:
            return a
    return None


def delete_application(application_id: int) -> None:
    with session_scope() as s:
        row = s.get(ApplicationRow, application_id)
        if row:
            s.delete(row)


# ---------------------------------------------------------------------------
# OAuth credentials
# ---------------------------------------------------------------------------
def save_credentials(token_json: str, scopes: Sequence[str], account: str = "default") -> None:
    with session_scope() as s:
        row = s.scalar(
            select(OAuthCredentialRow).where(
                OAuthCredentialRow.provider == "google",
                OAuthCredentialRow.account == account,
            )
        )
        if row is None:
            row = OAuthCredentialRow(provider="google", account=account)
            s.add(row)
        row.token_json = token_json
        row.scopes = json.dumps(list(scopes))


def load_credentials(account: str = "default") -> Optional[str]:
    with session_scope() as s:
        row = s.scalar(
            select(OAuthCredentialRow).where(
                OAuthCredentialRow.provider == "google",
                OAuthCredentialRow.account == account,
            )
        )
        return row.token_json if row and row.token_json else None


def clear_credentials(account: str = "default") -> None:
    with session_scope() as s:
        row = s.scalar(
            select(OAuthCredentialRow).where(
                OAuthCredentialRow.provider == "google",
                OAuthCredentialRow.account == account,
            )
        )
        if row:
            s.delete(row)
