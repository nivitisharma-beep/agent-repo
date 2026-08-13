"""Recruiter name + email column handling.

Covers the ambiguity that matters most: a bare 'Name' column sitting next to
'Company Name', and the assortment of junk real spreadsheets put in contact
cells.
"""

import io

import pytest

from app.models.schemas import JobInput
from app.services.excel_parser import (
    _clean_email,
    _clean_person_name,
    _split_contact,
    parse_excel,
)

openpyxl = pytest.importorskip("openpyxl")


def _workbook(rows: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


BASE = ["Company Name", "Job Description", "Company Description"]


# ---------------------------------------------------------------------------
# Column disambiguation
# ---------------------------------------------------------------------------
def test_bare_name_and_email_columns_are_detected():
    """The reported case: plain 'Name' and 'Email' headers."""
    data = _workbook(
        [
            BASE + ["Name", "Email"],
            ["Acme", "AI intern role", "Acme builds search", "Priya Sharma", "priya@acme.com"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.detected_columns["recruiter_name"] == "Name"
    assert parsed.detected_columns["recruiter_email"] == "Email"
    assert parsed.rows[0].recruiter_name == "Priya Sharma"
    assert parsed.rows[0].recruiter_email == "priya@acme.com"


def test_company_name_wins_over_bare_name():
    """'Company Name' must not lose its column to 'Name'."""
    data = _workbook(
        [
            ["Name", "Company Name", "Job Description", "Company Description"],
            ["Priya Sharma", "Acme", "AI intern", "builds search"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].company_name == "Acme"
    assert parsed.rows[0].recruiter_name == "Priya Sharma"


def test_bare_name_becomes_company_when_no_company_column():
    """With no other candidate, 'Name' is reclaimed for the required field."""
    data = _workbook(
        [
            ["Name", "JD", "About the company"],
            ["Acme", "AI intern role here", "Acme builds search tools"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].company_name == "Acme"


@pytest.mark.parametrize(
    "name_header",
    ["Name", "HR Name", "Recruiter Name", "Contact Person", "POC", "SPOC", "Hiring Manager"],
)
def test_name_header_variants(name_header):
    data = _workbook(
        [BASE + [name_header], ["Acme", "AI intern", "builds search", "Priya Sharma"]]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].recruiter_name == "Priya Sharma", name_header


@pytest.mark.parametrize(
    "email_header",
    ["Email", "Email ID", "HR Email", "Recruiter Email", "Mail ID", "Contact Email"],
)
def test_email_header_variants(email_header):
    data = _workbook(
        [BASE + [email_header], ["Acme", "AI intern", "builds search", "priya@acme.com"]]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].recruiter_email == "priya@acme.com", email_header


def test_name_and_email_both_present_with_odd_headers():
    data = _workbook(
        [
            ["Organisation", "JD", "About the company", "HR Name", "Mail ID"],
            ["Globex", "Backend intern", "payments", "Rahul Verma", "rahul@globex.io"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].company_name == "Globex"
    assert parsed.rows[0].recruiter_name == "Rahul Verma"
    assert parsed.rows[0].recruiter_email == "rahul@globex.io"


# ---------------------------------------------------------------------------
# Name cleaning
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Priya Sharma", "Priya Sharma"),
        ("  Priya Sharma  ", "Priya Sharma"),
        ("Mr. Rahul Verma", "Rahul Verma"),
        ("Dr Anita Rao", "Anita Rao"),
        ("Priya Sharma (HR)", "Priya Sharma"),
        ("Priya Sharma - Talent Partner", "Priya Sharma"),
        ("Priya Sharma | HR", "Priya Sharma"),
        ("Priya Sharma, HR Manager", "Priya Sharma"),
        ("PRIYA SHARMA", "Priya Sharma"),
        ("Priya Sharma <priya@acme.com>", "Priya Sharma"),
    ],
)
def test_person_name_cleaning(raw, expected):
    assert _clean_person_name(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "N/A", "n/a", "-", "TBD", "None", "not specified", "unknown", "?"],
)
def test_placeholders_become_empty_name(raw):
    assert _clean_person_name(raw) == ""


@pytest.mark.parametrize(
    "raw",
    ["HR", "Hiring Manager", "Recruiter", "Acme Technologies Pvt Ltd", "Globex Inc", "12345"],
)
def test_non_person_values_rejected(raw):
    """Better a neutral greeting than 'Hi Acme Technologies Pvt Ltd,'."""
    assert _clean_person_name(raw) == ""


def test_reversed_name_with_comma_is_preserved():
    """'Sharma, Priya' is a name, not a name plus a role."""
    assert _clean_person_name("Sharma, Priya") == "Sharma, Priya"


# ---------------------------------------------------------------------------
# Email cleaning
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("priya@acme.com", "priya@acme.com"),
        ("  priya@acme.com  ", "priya@acme.com"),
        ("mailto:priya@acme.com", "priya@acme.com"),
        ("Priya Sharma <priya@acme.com>", "priya@acme.com"),
        ("priya@acme.com.", "priya@acme.com"),
        ("Email: priya@acme.co.in", "priya@acme.co.in"),
    ],
)
def test_email_cleaning(raw, expected):
    assert _clean_email(raw) == expected


@pytest.mark.parametrize("raw", ["", "N/A", "-", "TBD", "not an email", "acme.com", "@acme"])
def test_invalid_emails_never_accepted(raw):
    assert _clean_email(raw) == ""


def test_email_is_never_guessed_from_company(monkeypatch):
    data = _workbook([BASE + ["Email"], ["Acme", "AI intern", "builds search", "N/A"]])
    parsed = parse_excel(data)
    assert parsed.rows[0].recruiter_email == ""


# ---------------------------------------------------------------------------
# Contact splitting across cells
# ---------------------------------------------------------------------------
def test_split_contact_normal_case():
    assert _split_contact("Priya Sharma", "priya@acme.com") == ("Priya Sharma", "priya@acme.com")


def test_split_contact_recovers_email_from_name_cell():
    name, email = _split_contact("priya@acme.com", "")
    assert email == "priya@acme.com"
    assert name == ""


def test_split_contact_recovers_name_from_email_cell():
    name, email = _split_contact("", "Priya Sharma <priya@acme.com>")
    assert name == "Priya Sharma"
    assert email == "priya@acme.com"


def test_split_contact_handles_both_placeholders():
    assert _split_contact("N/A", "-") == ("", "")


# ---------------------------------------------------------------------------
# Greeting name
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "full,first",
    [
        ("Priya Sharma", "Priya"),
        ("Rahul", "Rahul"),
        ("Anne-Marie Dubois", "Anne-Marie"),
        ("O'Brien Kelly", "O'Brien"),
        ("", ""),
    ],
)
def test_recipient_first_name(full, first):
    job = JobInput(company_name="Acme", job_description="jd", recruiter_name=full)
    assert job.recipient_first_name == first


def test_first_name_rejects_initials():
    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="P Sharma")
    assert job.recipient_first_name == ""


# ---------------------------------------------------------------------------
# Critic greeting checks
# ---------------------------------------------------------------------------
def test_critic_flags_wrong_greeting_name():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="Priya Sharma")
    draft = EmailDraft(subject="s", body="Hi Rahul,\n\nAcme looks great.\n\nJane")
    issues = _rule_checks(draft, job)
    assert any("Priya Sharma" in i for i in issues)


def test_critic_accepts_correct_first_name_greeting():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="Priya Sharma")
    draft = EmailDraft(subject="s", body="Hi Priya,\n\nAcme looks great.\n\nJane")
    issues = _rule_checks(draft, job)
    assert not any("Greeting" in i for i in issues)


def test_critic_accepts_surname_greeting():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="Priya Sharma")
    draft = EmailDraft(subject="s", body="Hi Sharma,\n\nAcme looks great.\n\nJane")
    issues = _rule_checks(draft, job)
    assert not any("Greeting" in i for i in issues)


def test_critic_still_flags_invented_name_when_none_supplied():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="")
    draft = EmailDraft(subject="s", body="Hi Sarah,\n\nAcme looks great.\n\nJane")
    issues = _rule_checks(draft, job)
    assert any("invents" in i for i in issues)


def test_generic_greeting_never_flagged():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="")
    draft = EmailDraft(subject="s", body="Hi there,\n\nAcme looks great.\n\nJane")
    issues = _rule_checks(draft, job)
    assert not any("Greeting" in i for i in issues)


def test_markdown_bold_does_not_hide_banned_phrases():
    from app.agents.email_critic import _rule_checks
    from app.models.schemas import EmailDraft

    job = JobInput(company_name="Acme", job_description="jd", recruiter_name="Priya Sharma")
    draft = EmailDraft(
        subject="s",
        body="Hi Priya,\n\nI **hope this email finds you well**. Applying for **AI Intern** at **Acme**.\n\nJane",
    )
    issues = _rule_checks(draft, job)
    assert any("banned phrase" in i.lower() for i in issues)
