"""End-to-end pipeline test with a stubbed LLM.

Proves the LangGraph wiring, the revision loop, per-row isolation and the
batch runner all work without making a single network call.
"""

import io

import pytest

from app.models.candidate import CandidateProfile, Experience, Project, Skills
from app.models.schemas import (
    CompanyResearch,
    EmailCritique,
    EmailDraft,
    ExtractedTitle,
    JobAnalysis,
    JobInput,
    MatchAnalysis,
)


# ---------------------------------------------------------------------------
# Stub LLM
# ---------------------------------------------------------------------------
class StubLLM:
    """Returns a canned, schema-valid object for whichever model is requested."""

    def __init__(self, approve_after: int = 0):
        self.approve_after = approve_after  # how many critiques reject first
        self.critique_calls = 0
        self.calls: list[str] = []
        self.seen_companies: list[str] = []

    def structured(self, system, user, schema, temperature=None, repair_attempts=1):
        self.calls.append(schema.__name__)

        if schema is ExtractedTitle:
            return ExtractedTitle(job_title="AI/ML Intern")

        if schema is JobAnalysis:
            return JobAnalysis(
                role="AI/ML Intern",
                required_skills=["Python", "PyTorch", "RAG"],
                preferred_skills=["LangGraph"],
                responsibilities=["Build retrieval pipelines"],
                domain="AI/ML",
                keywords=["RAG", "LLM"],
                personalization_opportunities=["They build document search for legal teams"],
            )

        if schema is CompanyResearch:
            return CompanyResearch(
                company_name="",
                what_they_do="Builds document search tools",
                main_product="Search platform",
                grounded=True,
            )

        if schema is MatchAnalysis:
            return MatchAnalysis(
                match_score=82,
                skill_breakdown=[
                    {"skill": "Python", "level": "strong", "evidence": "RAG pipeline project"},
                    {"skill": "PyTorch", "level": "partial", "evidence": "coursework"},
                    {"skill": "Kubernetes", "level": "missing", "evidence": ""},
                ],
                relevant_projects=["Vectorless RAG pipeline"],
                recommended_points_to_highlight=["Built a vectorless RAG pipeline"],
                score_rationale="1 strong, 1 partial, 1 missing required skill.",
            )

        if schema is EmailDraft:
            # Record which company each draft was written for, to prove isolation.
            for line in user.splitlines():
                if line.startswith("TARGET COMPANY:"):
                    self.seen_companies.append(line.split(":", 1)[1].strip())
            company = self.seen_companies[-1] if self.seen_companies else "the company"
            # Must land inside EMAIL_MIN_WORDS..EMAIL_MAX_WORDS or the critic's
            # deterministic length check will (correctly) reject it.
            filler = (
                "I built the retrieval layer end to end, handling chunking, ranking "
                "and evaluation, and measured the quality of results against a manual "
                "baseline before shipping it. That work involved reading a lot of "
                "messy source documents and deciding what structure to impose on them, "
                "which seems close to the problem described in the posting. I also "
                "wrote the ingestion tooling that kept the corpus current. "
            )
            body = (
                f"Hi there,\n\n"
                f"I'm Jane Doe, a computer science student applying for the AI/ML "
                f"Intern role at {company}.\n\n"
                f"I recently built a vectorless RAG pipeline in Python, which lines up "
                f"closely with the retrieval work described in the posting. {filler}\n\n"
                f"My resume is attached with more detail on both projects. Happy to "
                f"talk whenever suits you.\n\n"
                f"Best regards,\nJane Doe"
            )
            return EmailDraft(subject="Application for AI/ML Intern – Jane Doe", body=body)

        if schema is EmailCritique:
            self.critique_calls += 1
            approved = self.critique_calls > self.approve_after
            return EmailCritique(
                approved=approved,
                personalization_score=9 if approved else 4,
                relevance_score=9,
                conciseness_score=9,
                naturalness_score=9,
                factual_accuracy_score=10,
                genericness_score=9 if approved else 4,
                hallucination_risk_score=10,
                issues=[] if approved else ["Opening paragraph is too generic."],
                suggested_changes=[] if approved else ["Name a specific product."],
            )

        raise AssertionError(f"Unexpected schema requested: {schema}")

    def text(self, system, user, temperature=None):
        return ""


@pytest.fixture
def stub_llm(monkeypatch):
    stub = StubLLM()

    def _get():
        return stub

    for module in (
        "app.agents.job_analyzer",
        "app.agents.company_researcher",
        "app.agents.resume_matcher",
        "app.agents.email_writer",
        "app.agents.email_critic",
        "app.services.profile_extractor",
    ):
        monkeypatch.setattr(f"{module}.get_llm", _get, raising=False)
    return stub


@pytest.fixture
def profile():
    return CandidateProfile(
        name="Jane Doe",
        email="jane@example.com",
        experience=[Experience(company="Acme AI", role="ML Intern", technologies=["Python"])],
        projects=[Project(name="Vectorless RAG pipeline", technologies=["Python", "PyTorch"])],
        skills=Skills(programming_languages=["Python"], ai_ml=["RAG", "PyTorch"]),
    )


def _job(company="Globex") -> JobInput:
    return JobInput(
        company_name=company,
        job_description="We want an AI/ML intern to build retrieval systems in Python.",
        company_description=f"{company} builds document search tools for legal teams.",
        recruiter_email="hr@example.com",
    )


# ---------------------------------------------------------------------------
# Single application
# ---------------------------------------------------------------------------
def test_pipeline_produces_approved_email(stub_llm, profile):
    from app.agents.graph import run_application

    result = run_application(profile, _job(), resume_text="Jane Doe resume text")

    assert result.status == "Generated"
    assert result.match.match_score == 82
    assert result.email.subject.startswith("Application for")
    assert "Globex" in result.email.body
    assert result.critique.approved is True
    assert result.revision_count == 0


def test_pipeline_infers_missing_job_title(stub_llm, profile):
    from app.agents.graph import run_application

    result = run_application(profile, _job(), resume_text="")
    assert result.job.job_title == "AI/ML Intern"
    assert result.job.job_title_inferred is True


def test_pipeline_respects_supplied_job_title(stub_llm, profile):
    from app.agents.graph import run_application

    job = _job()
    job.job_title = "Machine Learning Intern"
    result = run_application(profile, job, resume_text="")
    assert result.job.job_title == "Machine Learning Intern"
    assert result.job.job_title_inferred is False
    assert "ExtractedTitle" not in stub_llm.calls


def test_revision_loop_runs_then_stops(monkeypatch, profile):
    """A rejected draft is rewritten, and the loop is bounded."""
    from app.agents.graph import run_application

    stub = StubLLM(approve_after=1)  # reject once, approve second time
    for module in (
        "app.agents.job_analyzer",
        "app.agents.company_researcher",
        "app.agents.resume_matcher",
        "app.agents.email_writer",
        "app.agents.email_critic",
        "app.services.profile_extractor",
    ):
        monkeypatch.setattr(f"{module}.get_llm", lambda: stub, raising=False)

    result = run_application(profile, _job(), resume_text="")
    assert result.revision_count == 1
    assert result.status == "Generated"
    assert stub.calls.count("EmailDraft") == 2


def test_revision_budget_is_not_infinite(monkeypatch, profile):
    from app.agents.graph import run_application

    stub = StubLLM(approve_after=999)  # never approves
    for module in (
        "app.agents.job_analyzer",
        "app.agents.company_researcher",
        "app.agents.resume_matcher",
        "app.agents.email_writer",
        "app.agents.email_critic",
        "app.services.profile_extractor",
    ):
        monkeypatch.setattr(f"{module}.get_llm", lambda: stub, raising=False)

    result = run_application(profile, _job(), resume_text="", max_revisions=2)
    assert result.revision_count == 2
    assert result.status == "Needs Review"  # surfaced, not silently approved


def test_pipeline_failure_is_contained(monkeypatch, profile):
    """An LLM outage marks the row Failed instead of raising."""
    from app.agents.graph import run_application
    from app.services.llm import LLMError

    class BrokenLLM(StubLLM):
        def structured(self, *a, **kw):
            raise LLMError("provider is down")

    broken = BrokenLLM()
    for module in ("app.agents.job_analyzer", "app.services.profile_extractor"):
        monkeypatch.setattr(f"{module}.get_llm", lambda: broken, raising=False)

    result = run_application(profile, _job(), resume_text="")
    assert result.status == "Failed"
    assert "provider is down" in result.error


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------
def test_batch_processes_every_row_in_order(stub_llm, profile):
    from app.services.batch import process_batch

    rows = [_job("Alpha"), _job("Beta"), _job("Gamma")]
    batch = process_batch(profile, profile_id=1, rows=rows, max_workers=3, persist=False)

    assert len(batch.results) == 3
    assert [r.job.company_name for r in batch.results] == ["Alpha", "Beta", "Gamma"]
    assert len(batch.succeeded) == 3


def test_company_context_never_leaks_between_rows(stub_llm, profile):
    """The core isolation guarantee from the spec."""
    from app.services.batch import process_batch

    rows = [_job("Alpha"), _job("Beta"), _job("Gamma")]
    batch = process_batch(profile, profile_id=1, rows=rows, max_workers=3, persist=False)

    for result in batch.results:
        body = result.email.body
        own = result.job.company_name
        assert own in body
        for other in {"Alpha", "Beta", "Gamma"} - {own}:
            assert other not in body


def test_batch_estimate_scales_with_rows():
    from app.services.batch import estimate_batch

    est = estimate_batch([_job("A"), _job("B")])
    assert est.row_count == 2
    assert est.llm_calls_min >= 10           # 5 nodes x 2 rows
    assert est.llm_calls_max > est.llm_calls_min


def test_batch_survives_a_failing_row(monkeypatch, profile):
    from app.services import batch as batch_module
    from app.models.schemas import ApplicationResult

    real = batch_module.run_application

    def flaky(prof, job, resume_text, *a, **kw):
        if job.company_name == "Beta":
            raise RuntimeError("row exploded")
        return ApplicationResult(job=job, status="Generated", email=EmailDraft(subject="s", body="b"))

    monkeypatch.setattr(batch_module, "run_application", flaky)

    result = batch_module.process_batch(
        profile, profile_id=1,
        rows=[_job("Alpha"), _job("Beta"), _job("Gamma")],
        max_workers=2, persist=False,
    )

    assert len(result.results) == 3
    assert len(result.failed) == 1
    assert result.failed[0].job.company_name == "Beta"
    assert len(result.succeeded) == 2


# ---------------------------------------------------------------------------
# Excel export
# ---------------------------------------------------------------------------
def test_export_roundtrips_through_openpyxl(stub_llm, profile):
    from openpyxl import load_workbook

    from app.services.batch import process_batch
    from app.services.excel_export import COLUMNS, build_workbook

    batch = process_batch(
        profile, profile_id=1, rows=[_job("Alpha"), _job("Beta")], max_workers=2, persist=False
    )
    data = build_workbook(batch.results)

    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert headers == COLUMNS
    assert ws.max_row == 3  # header + 2 rows

    companies = [ws.cell(row=r, column=1).value for r in (2, 3)]
    assert companies == ["Alpha", "Beta"]


def test_template_workbook_is_readable():
    from openpyxl import load_workbook

    from app.services.excel_export import build_template_workbook

    wb = load_workbook(io.BytesIO(build_template_workbook()))
    headers = [c.value for c in wb.active[1]]
    assert "Company Name" in headers
    assert "Job Description" in headers
    assert "Company Description" in headers
