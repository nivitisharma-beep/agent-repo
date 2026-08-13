import io

import pytest

from app.services.excel_parser import ExcelParseError, parse_excel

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


BASE_HEADERS = ["Company Name", "Job Description", "Company Description"]


def test_minimum_columns_parse():
    data = _workbook(
        [
            BASE_HEADERS,
            ["Acme", "Looking for an AI intern", "Acme builds search tools"],
            ["Globex", "Backend engineer wanted", "Globex does payments"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.unique_count == 2
    assert parsed.rows[0].company_name == "Acme"
    assert not parsed.missing_required()


def test_fuzzy_header_aliases():
    data = _workbook(
        [
            ["Organisation", "JD", "About the company", "Role"],
            ["Acme", "AI intern role", "Acme builds search", "AI Intern"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.unique_count == 1
    assert parsed.rows[0].job_title == "AI Intern"
    assert "company_name" in parsed.detected_columns


def test_missing_required_column_raises():
    data = _workbook([["Company Name", "Job Description"], ["Acme", "AI intern"]])
    with pytest.raises(ExcelParseError, match="Company Description"):
        parse_excel(data)


def test_duplicate_detection():
    data = _workbook(
        [
            BASE_HEADERS + ["Job Title"],
            ["Acme", "AI intern", "builds search", "AI Intern"],
            ["Acme", "AI intern", "builds search", "AI Intern"],
            ["Globex", "SWE intern", "payments", "SWE Intern"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.unique_count == 2
    assert parsed.duplicate_count == 1
    assert len(parsed.all_rows(include_duplicates=True)) == 3


def test_blank_rows_are_skipped():
    data = _workbook(
        [
            BASE_HEADERS,
            ["Acme", "AI intern", "builds search"],
            [None, None, None],
            ["", "", ""],
            ["Globex", "SWE intern", "payments"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.unique_count == 2
    assert parsed.skipped_empty_rows == 2


def test_header_not_on_first_row():
    data = _workbook(
        [
            ["My job tracker", None, None],
            [None, None, None],
            BASE_HEADERS,
            ["Acme", "AI intern", "builds search"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.header_row_index == 3
    assert parsed.unique_count == 1


def test_recruiter_email_never_guessed():
    data = _workbook(
        [
            BASE_HEADERS + ["Recruiter Email"],
            ["Acme", "AI intern", "builds search", "not-an-email"],
            ["Globex", "SWE intern", "payments", "hr@globex.com"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.rows[0].recruiter_email == ""
    assert parsed.rows[1].recruiter_email == "hr@globex.com"


def test_row_without_jd_is_flagged_not_processed():
    data = _workbook(
        [
            BASE_HEADERS,
            ["Acme", "", "builds search"],
            ["Globex", "SWE intern", "payments"],
        ]
    )
    parsed = parse_excel(data)
    assert parsed.unique_count == 1
    assert parsed.incomplete_rows


def test_unreadable_file_raises():
    with pytest.raises(ExcelParseError):
        parse_excel(b"not a workbook at all")
