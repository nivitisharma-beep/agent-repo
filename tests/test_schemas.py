import pytest

from app.models.candidate import CandidateProfile, Experience, Project, Skills
from app.models.schemas import EmailCritique, EmailDraft, JobInput, MatchAnalysis
from app.services.llm import LLMError, extract_json


# --------------------------------------------------------------------------
# Candidate profile
# --------------------------------------------------------------------------
def test_empty_profile_is_valid_but_not_usable():
    profile = CandidateProfile()
    assert profile.is_usable() is False
    assert "name" in profile.missing_core_fields()


def test_profile_with_project_is_usable():
    profile = CandidateProfile(
        name="Jane Doe",
        projects=[Project(name="RAG pipeline", technologies=["Python"])],
    )
    assert profile.is_usable() is True


def test_skills_flat_deduplicates_case_insensitively():
    skills = Skills(programming_languages=["Python", "python"], ai_ml=["PyTorch"])
    assert skills.flat() == ["Python", "PyTorch"]


def test_prompt_block_contains_only_provided_facts():
    profile = CandidateProfile(
        name="Jane Doe",
        email="jane@example.com",
        experience=[Experience(company="Acme", role="ML Intern", technologies=["PyTorch"])],
    )
    block = profile.to_prompt_block()
    assert "Jane Doe" in block
    assert "ML Intern at Acme" in block
    assert "PROJECTS" not in block  # no empty sections invented


def test_profile_survives_json_roundtrip():
    profile = CandidateProfile(name="Jane", skills=Skills(ai_ml=["RAG"]))
    restored = CandidateProfile.model_validate_json(profile.model_dump_json())
    assert restored.skills.ai_ml == ["RAG"]


# --------------------------------------------------------------------------
# Agent output schemas
# --------------------------------------------------------------------------
def test_match_score_is_clamped():
    assert MatchAnalysis(match_score=150).match_score == 100
    assert MatchAnalysis(match_score=-20).match_score == 0


def test_skill_level_falls_back_to_missing():
    match = MatchAnalysis.model_validate(
        {"match_score": 50, "skill_breakdown": [{"skill": "Python", "level": "amazing"}]}
    )
    assert match.skill_breakdown[0].level == "missing"


def test_critique_scores_clamped_to_ten():
    critique = EmailCritique(personalization_score=99, relevance_score=-4)
    assert critique.personalization_score == 10
    assert critique.relevance_score == 0


def test_email_word_count():
    assert EmailDraft(subject="x", body="one two three").word_count == 3


def test_job_input_dedupe_key_is_case_insensitive():
    a = JobInput(company_name="Acme", job_description="jd", job_title="AI Intern")
    b = JobInput(company_name="acme", job_description="other", job_title="ai intern")
    assert a.dedupe_key() == b.dedupe_key()


# --------------------------------------------------------------------------
# JSON extraction
# --------------------------------------------------------------------------
def test_extract_plain_json():
    assert extract_json('{"a": 1}') == {"a": 1}


def test_extract_fenced_json():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_extract_json_with_preamble():
    assert extract_json('Sure! Here you go:\n{"a": 1}\nHope that helps.') == {"a": 1}


def test_extract_nested_json():
    raw = '{"outer": {"inner": [1, 2]}, "s": "has } brace"}'
    assert extract_json(raw)["outer"]["inner"] == [1, 2]


def test_extract_json_raises_on_garbage():
    with pytest.raises(LLMError):
        extract_json("no json here at all")


def test_extract_json_raises_on_empty():
    with pytest.raises(LLMError):
        extract_json("")
