import pytest

from app.models.candidate import CandidateProfile, Project
from app.models.schemas import ApplicationResult, EmailDraft, JobInput, MatchAnalysis


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Point the ORM at a throwaway SQLite file for every test."""
    from app.services import database

    monkeypatch.setattr(database, "_engine", None, raising=False)
    monkeypatch.setattr(database, "_SessionFactory", None, raising=False)

    from app.config import settings

    monkeypatch.setattr(
        type(settings), "sqlalchemy_url",
        property(lambda self: f"sqlite:///{tmp_path/'test.db'}"),
    )
    database.init_db()
    yield database
    monkeypatch.setattr(database, "_engine", None, raising=False)
    monkeypatch.setattr(database, "_SessionFactory", None, raising=False)


def _profile() -> CandidateProfile:
    return CandidateProfile(
        name="Jane Doe",
        email="jane@example.com",
        projects=[Project(name="RAG pipeline", technologies=["Python"])],
    )


def _result(company="Acme") -> ApplicationResult:
    return ApplicationResult(
        job=JobInput(company_name=company, job_description="AI intern", job_title="AI Intern"),
        match=MatchAnalysis(match_score=82, strong_matches=["Python"]),
        email=EmailDraft(subject="Application for AI Intern", body="Hi there, ..."),
        status="Generated",
    )


def test_save_and_load_profile(temp_db):
    pid = temp_db.save_profile(_profile())
    loaded = temp_db.get_active_profile()
    assert loaded is not None
    loaded_id, profile = loaded
    assert loaded_id == pid
    assert profile.name == "Jane Doe"
    assert profile.projects[0].name == "RAG pipeline"


def test_save_profile_upserts_same_label(temp_db):
    first = temp_db.save_profile(_profile())
    updated = _profile()
    updated.name = "Jane Q. Doe"
    second = temp_db.save_profile(updated)
    assert first == second
    assert temp_db.get_active_profile()[1].name == "Jane Q. Doe"


def test_save_resume_deactivates_previous(temp_db):
    pid = temp_db.save_profile(_profile())
    temp_db.save_resume(pid, "old.pdf", "application/pdf", "/tmp/old.pdf", "old text")
    temp_db.save_resume(pid, "new.pdf", "application/pdf", "/tmp/new.pdf", "new text")
    active = temp_db.get_active_resume(pid)
    assert active.filename == "new.pdf"


def test_application_crud_cycle(temp_db):
    pid = temp_db.save_profile(_profile())
    app_id = temp_db.save_application(pid, _result(), batch_id="batch1")

    rows = temp_db.list_applications()
    assert len(rows) == 1
    assert rows[0]["company"] == "Acme"
    assert rows[0]["match_score"] == 82
    assert rows[0]["subject"] == "Application for AI Intern"

    temp_db.update_email_body(app_id, "New subject", "New body")
    temp_db.update_recipient(app_id, "hr@acme.com")
    row = temp_db.get_application(app_id)
    assert row["subject"] == "New subject"
    assert row["recipient_email"] == "hr@acme.com"

    temp_db.set_gmail_draft(app_id, "draft-123", "Created")
    row = temp_db.get_application(app_id)
    assert row["gmail_draft_id"] == "draft-123"
    assert row["status"] == "Draft Created"

    temp_db.set_application_status(app_id, "Interview")
    assert temp_db.get_application(app_id)["status"] == "Interview"

    temp_db.delete_application(app_id)
    assert temp_db.list_applications() == []


def test_saving_same_result_twice_updates_in_place(temp_db):
    pid = temp_db.save_profile(_profile())
    result = _result()
    result.db_id = temp_db.save_application(pid, result)
    result.email.subject = "Changed"
    temp_db.save_application(pid, result)
    rows = temp_db.list_applications()
    assert len(rows) == 1
    assert rows[0]["subject"] == "Changed"


def test_credentials_roundtrip(temp_db):
    temp_db.save_credentials('{"token": "abc"}', ["scope-a"])
    assert temp_db.load_credentials() == '{"token": "abc"}'
    temp_db.save_credentials('{"token": "xyz"}', ["scope-a"])
    assert temp_db.load_credentials() == '{"token": "xyz"}'
    temp_db.clear_credentials()
    assert temp_db.load_credentials() is None


def test_deleting_profile_cascades(temp_db):
    pid = temp_db.save_profile(_profile())
    temp_db.save_application(pid, _result())
    temp_db.delete_profile(pid)
    assert temp_db.list_applications() == []
    assert temp_db.get_active_profile() is None
