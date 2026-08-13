import pytest

from app.services.resume_parser import ResumeParseError, extract_text

SAMPLE = (
    "Jane Doe\njane@example.com | +91 98765 43210\n\n"
    "EDUCATION\nIIT Roorkee, B.Tech Computer Science, 2022-2026, CGPA 8.9\n\n"
    "EXPERIENCE\nML Intern, Acme AI (May 2025 - Jul 2025)\n"
    "- Built a vectorless RAG pipeline using Python and PyTorch\n\n"
    "SKILLS\nPython, PyTorch, LangGraph, SQL, Docker\n"
)


def _make_pdf(text: str) -> bytes:
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def _make_docx(text: str) -> bytes:
    docx = pytest.importorskip("docx")
    import io

    document = docx.Document()
    for line in text.split("\n"):
        document.add_paragraph(line)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_pdf_extraction_roundtrip():
    data = _make_pdf(SAMPLE)
    text = extract_text(data, "resume.pdf")
    assert "Jane Doe" in text
    assert "vectorless RAG pipeline" in text


def test_docx_extraction_roundtrip():
    data = _make_docx(SAMPLE)
    text = extract_text(data, "resume.docx")
    assert "Jane Doe" in text
    assert "PyTorch" in text


def test_docx_reads_table_cells():
    docx = pytest.importorskip("docx")
    import io

    document = docx.Document()
    document.add_paragraph("John Smith")
    # Pad past MIN_USABLE_CHARS so this exercises table extraction, not the
    # short-document guard.
    document.add_paragraph(
        "Backend engineer with experience building distributed services. "
        "Previously interned at two startups working on infrastructure."
    )
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Skills"
    table.rows[0].cells[1].text = "Rust, Kubernetes"
    buf = io.BytesIO()
    document.save(buf)

    text = extract_text(buf.getvalue(), "resume.docx")
    assert "Kubernetes" in text
    assert "Skills" in text


def test_unsupported_extension_rejected():
    with pytest.raises(ResumeParseError, match="Unsupported file type"):
        extract_text(b"x" * 500, "resume.rtf")


def test_empty_file_rejected():
    with pytest.raises(ResumeParseError, match="empty"):
        extract_text(b"", "resume.pdf")


def test_corrupt_pdf_rejected():
    with pytest.raises(ResumeParseError):
        extract_text(b"this is definitely not a pdf" * 20, "resume.pdf")


def test_too_little_text_rejected():
    data = _make_pdf("Hi")
    with pytest.raises(ResumeParseError, match="Almost no text"):
        extract_text(data, "resume.pdf")
