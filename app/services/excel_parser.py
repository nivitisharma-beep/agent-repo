"""Excel (.xlsx) bulk-input parsing.

Handles: loading, header detection, fuzzy column mapping, validation, row
parsing, empty-row filtering, normalisation and duplicate detection.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Union

from app.models.schemas import JobInput

REQUIRED_FIELDS = ("company_name", "job_description", "company_description")

# Canonical field -> accepted header aliases (normalised, lowercase).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "company_name": (
        "company", "company name", "companyname", "organisation", "organization",
        "organisation name", "organization name", "employer", "firm", "startup",
        "company/organisation", "name of company",
    ),
    "job_description": (
        "job description", "jobdescription", "jd", "job desc", "description",
        "role description", "job description/responsibilities", "responsibilities",
        "job details", "job description / responsibilities", "position description",
        "job summary", "requirements",
    ),
    "company_description": (
        "company description", "companydescription", "about company", "about the company",
        "company info", "company information", "company overview", "about",
        "what the company does", "company details", "org description",
    ),
    "job_title": (
        "job title", "jobtitle", "title", "role", "position", "designation",
        "role title", "job role", "profile", "opening",
    ),
    "recruiter_email": (
        "recruiter email", "recruiteremail", "email", "hr email", "contact email",
        "hiring manager email", "recipient", "recipient email", "to", "email id",
        "email address", "mail", "mail id", "recruiter mail", "hr mail",
        "poc email", "spoc email", "contact mail", "e mail",
    ),
    "recruiter_name": (
        "recruiter name", "recruiter", "hiring manager", "hiring manager name",
        "contact name", "hr name", "hr", "contact person", "poc", "poc name",
        "spoc", "spoc name", "name", "person", "person name", "point of contact",
        "recruiter/hr name", "contact", "hr poc", "talent partner",
    ),
    "company_url": (
        "company url", "companyurl", "website", "company website", "site",
        "company link", "url",
    ),
    "job_url": (
        "job url", "joburl", "job link", "posting url", "application link",
        "job posting", "apply link", "link",
    ),
    "location": ("location", "city", "job location", "place", "work location"),
    "additional_context": (
        "additional context", "notes", "note", "comments", "remarks",
        "extra context", "context", "other",
    ),
}

MAX_HEADER_SEARCH_ROWS = 10


class ExcelParseError(Exception):
    """Raised when the workbook cannot be read or is missing required columns."""


@dataclass
class ParsedExcel:
    rows: list[JobInput] = field(default_factory=list)
    duplicates: list[JobInput] = field(default_factory=list)
    detected_columns: dict[str, str] = field(default_factory=dict)  # canonical -> header text
    unmapped_columns: list[str] = field(default_factory=list)
    skipped_empty_rows: int = 0
    incomplete_rows: list[tuple[int, list[str]]] = field(default_factory=list)
    total_data_rows: int = 0
    header_row_index: int = 1

    @property
    def unique_count(self) -> int:
        return len(self.rows)

    @property
    def duplicate_count(self) -> int:
        return len(self.duplicates)

    def missing_required(self) -> list[str]:
        return [f for f in REQUIRED_FIELDS if f not in self.detected_columns]

    def all_rows(self, include_duplicates: bool) -> list[JobInput]:
        return self.rows + self.duplicates if include_duplicates else list(self.rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _norm_header(value: object) -> str:
    if value is None:
        return ""
    s = str(value).strip().lower()
    s = s.replace("_", " ").replace("-", " ")
    s = re.sub(r"[^a-z0-9/ ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _rank_matches(header: str) -> list[tuple[int, str]]:
    """Score every canonical field against one header, best first.

    Exact alias hits beat "alias appears inside the header", which beats
    "header appears inside the alias". Longer aliases win ties, so
    'Company Name' resolves to company_name while a bare 'Name' does not.
    """
    norm = _norm_header(header)
    if not norm:
        return []

    best: dict[str, int] = {}

    def bump(field: str, score: int) -> None:
        if score > best.get(field, -1):
            best[field] = score

    for field_name, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if norm == alias:
                bump(field_name, 1000 + len(alias))
            elif alias in norm:
                bump(field_name, 500 + len(alias))
            elif norm in alias:
                bump(field_name, 100 + len(alias))

    return sorted(((score, field) for field, score in best.items()), reverse=True)


def _match_column(header: str) -> Optional[str]:
    """Best single guess for one header, ignoring what other columns claimed."""
    ranked = _rank_matches(header)
    return ranked[0][1] if ranked else None


def _assign_columns(headers: list[str]) -> dict[str, int]:
    """Assign headers to canonical fields, strongest match first.

    Global greedy assignment rather than per-header guessing: with columns
    'Company Name' and 'Name', the former claims company_name at a higher
    score, leaving 'Name' free to become recruiter_name instead of being
    dropped as a duplicate.
    """
    candidates: list[tuple[int, str, int]] = []
    for col_idx, text in enumerate(headers):
        for score, field_name in _rank_matches(text):
            candidates.append((score, field_name, col_idx))

    # Highest score first; ties broken by left-most column for stability.
    candidates.sort(key=lambda item: (-item[0], item[2]))

    mapping: dict[str, int] = {}
    used_columns: set[int] = set()
    for _score, field_name, col_idx in candidates:
        if field_name in mapping or col_idx in used_columns:
            continue
        mapping[field_name] = col_idx
        used_columns.add(col_idx)

    return _repair_required(mapping, headers)


def _repair_required(mapping: dict[str, int], headers: list[str]) -> dict[str, int]:
    """Reclaim an ambiguous column when a required field would otherwise be missing.

    A sheet whose only company column is headed 'Name' should still work:
    'Name' initially resolves to recruiter_name, but with no company column
    present it is handed back to company_name.
    """
    for required in REQUIRED_FIELDS:
        if required in mapping:
            continue
        for field_name, col_idx in list(mapping.items()):
            if field_name in REQUIRED_FIELDS:
                continue
            if any(f == required for _s, f in _rank_matches(headers[col_idx])):
                mapping[required] = col_idx
                del mapping[field_name]
                break
    return mapping


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


# Spreadsheets are full of these. They mean "no value", not a real name/address.
PLACEHOLDERS = {
    "", "-", "--", "---", "n/a", "n.a.", "na", "nil", "none", "null", "tbd", "tba",
    "not specified", "not available", "not found", "unknown", "?", "x", "xx",
    "no email", "no name", "pending", "todo",
}

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*[\w]")

TITLE_RE = re.compile(
    r"^(mr|mrs|ms|miss|dr|prof|shri|smt|sir|madam)\.?\s+", re.IGNORECASE
)

# Suffixes that mean the cell holds an organisation, not a person.
COMPANY_SUFFIXES = (
    "pvt", "ltd", "limited", "inc", "llc", "llp", "gmbh", "corp", "corporation",
    "technologies", "solutions", "systems", "labs", "industries", "consulting",
)

ROLE_KEYWORDS = (
    "hr", "hiring", "recruiter", "recruiting", "recruitment", "talent",
    "manager", "lead", "head", "director", "founder", "ceo", "cto", "coo",
    "partner", "associate", "executive", "specialist", "coordinator",
    "team", "acquisition", "sourcing", "staffing", "people", "careers",
    "poc", "spoc", "contact", "person", "admin", "support", "info",
)


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in PLACEHOLDERS


def _clean_email(value: str) -> str:
    """Return the address only if it really looks like one. Never guess."""
    if not value or _is_placeholder(value):
        return ""
    value = value.strip().replace("mailto:", "")
    m = EMAIL_RE.search(value)
    return m.group(0).rstrip(".,;") if m else ""


def _clean_person_name(value: str) -> str:
    """Normalise a recruiter name, or return "" if the cell isn't one.

    Returning "" is always safe: the email writer falls back to a neutral
    greeting rather than addressing someone by a guessed name.
    """
    if not value or _is_placeholder(value):
        return ""

    name = value.strip()

    # "Priya Sharma <priya@acme.com>" or a bare address in the name column.
    name = re.sub(r"<[^>]*>", " ", name)
    name = EMAIL_RE.sub(" ", name)

    # Drop parenthetical annotations: "Priya Sharma (HR)".
    name = re.sub(r"\([^)]*\)", " ", name)

    # Trim a trailing role: "Priya Sharma - Talent Partner", "Priya | HR".
    for separator in ("|", " - ", " – ", " — ", "/"):
        if separator in name:
            name = name.split(separator)[0]

    # "Priya Sharma, HR Manager" — only strip when the tail looks like a role,
    # so "Sharma, Priya" is left intact.
    if "," in name:
        head, _, tail = name.partition(",")
        if any(word in tail.lower() for word in ROLE_KEYWORDS):
            name = head

    name = TITLE_RE.sub("", name.strip())
    name = re.sub(r"\s+", " ", name).strip(" .,;:-")

    if not name or len(name) > 60:
        return ""
    if any(ch.isdigit() for ch in name):
        return ""

    words = name.lower().replace(".", "").split()
    if any(suffix in words for suffix in COMPANY_SUFFIXES):
        return ""
    # A cell that is only a role ("HR", "Hiring Manager") is not a person.
    if all(word in ROLE_KEYWORDS for word in words):
        return ""
    if not re.search(r"[A-Za-z]{2}", name):
        return ""

    # "PRIYA SHARMA" would otherwise produce "Hi PRIYA,".
    if name.isupper():
        name = name.title()

    return name


def _split_contact(name_raw: str, email_raw: str) -> tuple[str, str]:
    """Resolve name and address, whichever cell each happens to live in."""
    email = _clean_email(email_raw) or _clean_email(name_raw)

    name = _clean_person_name(name_raw)
    if not name and email_raw:
        # "Priya Sharma <priya@acme.com>" stored in the email column.
        display = EMAIL_RE.sub(" ", email_raw.replace("<", " ").replace(">", " "))
        name = _clean_person_name(display)

    return name, email


def _clean_url(value: str) -> str:
    if not value:
        return ""
    value = value.strip()
    if value.lower().startswith(("http://", "https://")):
        return value
    if re.match(r"^[\w-]+(\.[\w-]+)+(/.*)?$", value):
        return "https://" + value
    return ""


# ---------------------------------------------------------------------------
# Main entry points
# ---------------------------------------------------------------------------
def _load_workbook(source: Union[bytes, str, Path]):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ExcelParseError(
            "openpyxl is not installed. Run: pip install -r requirements.txt"
        ) from exc

    try:
        if isinstance(source, bytes):
            return load_workbook(io.BytesIO(source), data_only=True, read_only=True)
        path = Path(source)
        if not path.exists():
            raise ExcelParseError(f"File not found: {path}")
        if path.suffix.lower() not in {".xlsx", ".xlsm"}:
            raise ExcelParseError(
                f"Unsupported file type '{path.suffix}'. Please upload a .xlsx file "
                "(if you have a .csv or .xls, re-save it as .xlsx in Excel or Sheets)."
            )
        return load_workbook(path, data_only=True, read_only=True)
    except ExcelParseError:
        raise
    except Exception as exc:
        raise ExcelParseError(
            "This file could not be read as an Excel workbook. Make sure it is a "
            "valid, non-corrupt .xlsx file."
        ) from exc


def _find_header_row(grid: list[list[object]]) -> tuple[int, dict[str, str], list[str]]:
    """Scan the first rows for the one that maps to the most known columns.

    Rows are ranked by how many *required* fields they resolve first, so a
    stray title row can never outrank the real header.
    """
    best_idx, best_map, best_headers = 0, {}, []
    best_rank = (-1, -1)

    for idx, row in enumerate(grid[:MAX_HEADER_SEARCH_ROWS]):
        headers = [_cell_text(cell) for cell in row]
        mapping = _assign_columns(headers)
        rank = (
            sum(1 for f in REQUIRED_FIELDS if f in mapping),
            len(mapping),
        )
        if rank > best_rank:
            best_rank = rank
            best_idx = idx
            best_headers = headers
            best_map = {field: str(col) for field, col in mapping.items()}

    return best_idx, best_map, best_headers


def parse_excel(source: Union[bytes, str, Path], sheet_name: Optional[str] = None) -> ParsedExcel:
    """Parse an Excel workbook into JobInput rows.

    Raises ExcelParseError only for unreadable files or missing required
    columns. Row-level problems are reported inside the result object.
    """
    wb = _load_workbook(source)
    try:
        ws = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb[wb.sheetnames[0]]
        grid = [list(row) for row in ws.iter_rows(values_only=True)]
    finally:
        try:
            wb.close()
        except Exception:
            pass

    if not grid:
        raise ExcelParseError("The workbook has no rows.")

    header_idx, col_index_map, header_texts = _find_header_row(grid)
    if not col_index_map:
        raise ExcelParseError(
            "No recognisable column headers were found. The first row should contain "
            "headers such as: Company Name, Job Description, Company Description."
        )

    detected = {
        canonical: (header_texts[int(pos)] if int(pos) < len(header_texts) else canonical)
        for canonical, pos in col_index_map.items()
    }
    mapped_positions = {int(p) for p in col_index_map.values()}
    unmapped = [
        h for i, h in enumerate(header_texts) if h and i not in mapped_positions
    ]

    result = ParsedExcel(
        detected_columns=detected,
        unmapped_columns=unmapped,
        header_row_index=header_idx + 1,
    )

    missing = result.missing_required()
    if missing:
        pretty = {
            "company_name": "Company Name",
            "job_description": "Job Description",
            "company_description": "Company Description",
        }
        raise ExcelParseError(
            "Missing required column(s): "
            + ", ".join(pretty[m] for m in missing)
            + ".\n\nPlease upload an Excel file containing at least:\n"
            "- Company Name\n- Job Description\n- Company Description"
        )

    seen: set[str] = set()
    for offset, raw_row in enumerate(grid[header_idx + 1 :], start=header_idx + 2):
        values: dict[str, str] = {}
        for canonical, pos in col_index_map.items():
            i = int(pos)
            values[canonical] = _cell_text(raw_row[i]) if i < len(raw_row) else ""

        if not any(values.values()):
            result.skipped_empty_rows += 1
            continue

        result.total_data_rows += 1

        missing_here = [f for f in REQUIRED_FIELDS if not values.get(f)]
        # A row with no company name or no JD cannot produce an email at all.
        if not values.get("company_name") or not values.get("job_description"):
            result.incomplete_rows.append((offset, missing_here))
            continue
        if missing_here:
            # Company description missing is tolerable — record it and continue.
            result.incomplete_rows.append((offset, missing_here))

        recruiter_name, recruiter_email = _split_contact(
            values.get("recruiter_name", ""), values.get("recruiter_email", "")
        )

        job = JobInput(
            company_name=values.get("company_name", ""),
            job_description=values.get("job_description", ""),
            company_description=values.get("company_description", ""),
            job_title=values.get("job_title", ""),
            recruiter_email=recruiter_email,
            recruiter_name=recruiter_name,
            company_url=_clean_url(values.get("company_url", "")),
            job_url=_clean_url(values.get("job_url", "")),
            location=values.get("location", ""),
            additional_context=values.get("additional_context", ""),
            source_row=offset,
        )

        key = job.dedupe_key()
        if key in seen:
            result.duplicates.append(job)
        else:
            seen.add(key)
            result.rows.append(job)

    if not result.rows and not result.duplicates:
        raise ExcelParseError(
            "No usable rows were found. Every row needs at least a Company Name "
            "and a Job Description."
        )

    return result


def preview_table(rows: Iterable[JobInput], limit: int = 10) -> list[dict]:
    """Small dict list for st.dataframe previews."""
    out = []
    for job in list(rows)[:limit]:
        out.append(
            {
                "Row": job.source_row,
                "Company": job.company_name,
                "Job Title": job.job_title or "(will be inferred)",
                "Recruiter": job.recruiter_name or "—",
                "Recruiter Email": job.recruiter_email or "Not specified",
                "JD (preview)": (job.job_description[:90] + "…")
                if len(job.job_description) > 90
                else job.job_description,
            }
        )
    return out
