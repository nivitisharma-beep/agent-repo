"""Resume text extraction (PDF via PyMuPDF, DOCX via python-docx).

This module does *text extraction only*. Turning text into a structured
CandidateProfile is the job of `profile_extractor.py`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Union

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MIN_USABLE_CHARS = 120


class ResumeParseError(Exception):
    """Raised for unsupported, corrupt or empty resumes."""


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\ufeff", "")
    # Collapse runs of blank lines and trailing spaces without destroying layout.
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{3,}", "  ", text)
    return text.strip()


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def extract_pdf(data: bytes) -> str:
    # PyMuPDF >= 1.24 exposes `pymupdf`; older releases only ship `fitz`.
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise ResumeParseError(
                "PyMuPDF is not installed. Run: pip install -r requirements.txt"
            ) from exc

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ResumeParseError(
            "This PDF could not be opened. It may be corrupt or password-protected."
        ) from exc

    try:
        if doc.needs_pass:
            raise ResumeParseError("This PDF is password-protected. Please upload an unlocked copy.")
        pages = []
        for page in doc:
            try:
                pages.append(page.get_text("text"))
            except Exception:
                continue
    finally:
        doc.close()

    return _clean("\n".join(pages))


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def extract_docx(data: bytes) -> str:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover
        raise ResumeParseError(
            "python-docx is not installed. Run: pip install -r requirements.txt"
        ) from exc

    import io

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ResumeParseError(
            "This DOCX could not be opened. If it is an old .doc file, save it as .docx first."
        ) from exc

    parts: list[str] = [p.text for p in document.paragraphs]

    # Many resumes lay content out in tables — capture those cells too.
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            # Avoid duplicating merged cells repeated across the row.
            deduped, prev = [], None
            for c in cells:
                if c and c != prev:
                    deduped.append(c)
                prev = c
            if deduped:
                parts.append("  ".join(deduped))

    return _clean("\n".join(parts))


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------
def extract_text(data: bytes, filename: str) -> str:
    """Extract plain text from resume bytes based on the file extension."""
    if not data:
        raise ResumeParseError("The uploaded file is empty.")

    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ResumeParseError(
            f"Unsupported file type '{ext or '(none)'}'. Please upload a .pdf or .docx resume."
        )

    if ext == ".pdf":
        text = extract_pdf(data)
    elif ext == ".docx":
        text = extract_docx(data)
    else:
        text = _clean(data.decode("utf-8", errors="replace"))

    if len(text) < MIN_USABLE_CHARS:
        raise ResumeParseError(
            "Almost no text could be extracted. If your resume is a scanned image, "
            "please upload a text-based PDF or a DOCX file instead."
        )
    return text


def extract_text_from_path(path: Union[str, Path]) -> str:
    p = Path(path)
    if not p.exists():
        raise ResumeParseError(f"File not found: {p}")
    return extract_text(p.read_bytes(), p.name)
