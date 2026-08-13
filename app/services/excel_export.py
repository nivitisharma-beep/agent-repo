"""Export processed applications back to an .xlsx workbook."""

from __future__ import annotations

import io
from typing import Iterable, Sequence

from app.models.schemas import ApplicationResult

COLUMNS = [
    "Company",
    "Job Title",
    "Title Source",
    "Recruiter Name",
    "Recruiter Email",
    "Match Score",
    "Relevant Skills",
    "Missing Skills",
    "Generated Subject",
    "Generated Email",
    "Critic Approved",
    "Revisions",
    "Processing Status",
    "Gmail Draft Status",
    "Error",
]


def _row(result: ApplicationResult, gmail_status_map: dict[int, str] | None = None) -> list:
    job = result.job
    match = result.match
    email = result.email
    critique = result.critique

    gmail_status = "Not created"
    if gmail_status_map and result.db_id in gmail_status_map:
        gmail_status = gmail_status_map[result.db_id]

    return [
        job.company_name,
        job.job_title or (result.job_analysis.role if result.job_analysis else ""),
        "Inferred by AI" if job.job_title_inferred else "From file",
        job.recruiter_name or "Not specified",
        job.recruiter_email or "Not specified",
        match.match_score if match else 0,
        ", ".join(match.strong_matches) if match else "",
        ", ".join(match.missing_requirements) if match else "",
        email.subject if email else "",
        email.body if email else "",
        "Yes" if (critique and critique.approved) else "No",
        result.revision_count,
        result.status,
        gmail_status,
        result.error,
    ]


def build_workbook(
    results: Sequence[ApplicationResult],
    gmail_status_map: dict[int, str] | None = None,
) -> bytes:
    """Return .xlsx bytes ready for st.download_button."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Applications"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="2F5597")
    ws.append(COLUMNS)
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")

    for result in results:
        ws.append(_row(result, gmail_status_map))

    widths = {
        "Company": 26,
        "Job Title": 26,
        "Title Source": 14,
        "Recruiter Name": 22,
        "Recruiter Email": 28,
        "Match Score": 12,
        "Relevant Skills": 40,
        "Missing Skills": 32,
        "Generated Subject": 46,
        "Generated Email": 80,
        "Critic Approved": 14,
        "Revisions": 10,
        "Processing Status": 18,
        "Gmail Draft Status": 20,
        "Error": 40,
    }
    for idx, name in enumerate(COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = widths.get(name, 20)

    email_col = COLUMNS.index("Generated Email") + 1
    for row_idx in range(2, ws.max_row + 1):
        ws.cell(row=row_idx, column=email_col).alignment = Alignment(
            wrap_text=True, vertical="top"
        )

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_template_workbook() -> bytes:
    """A starter jobs.xlsx the user can fill in."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    headers = [
        "Company Name",
        "Job Description",
        "Company Description",
        "Job Title",
        "Recruiter Name",
        "Recruiter Email",
        "Company URL",
        "Job URL",
        "Location",
        "Additional Context",
    ]
    wb = Workbook()
    ws = wb.active
    ws.title = "Jobs"
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2F5597")

    ws.append(
        [
            "Example Corp",
            "We are looking for an AI/ML intern to work on retrieval systems. "
            "Required: Python, PyTorch, LLMs. Nice to have: LangGraph, Docker.",
            "Example Corp builds document search tools for legal teams.",
            "AI/ML Intern",
            "Priya Sharma",
            "priya@example.com",
            "https://example.com",
            "",
            "Remote",
            "",
        ]
    )

    for idx, name in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = 30 if idx <= 3 else 20
    ws.freeze_panes = "A2"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
