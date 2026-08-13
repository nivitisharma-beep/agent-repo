"""Gmail service tests.

Every Google call is mocked. Nothing here touches the network and nothing
here can send a real email.
"""

import base64
import json
from email import message_from_bytes
from unittest.mock import MagicMock, patch

import pytest

from app.services import gmail_service


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def fake_service():
    """A stand-in for the googleapiclient Gmail resource."""
    service = MagicMock()
    service.users.return_value.drafts.return_value.create.return_value.execute.return_value = {
        "id": "draft-abc123",
        "message": {"id": "msg-1"},
    }
    service.users.return_value.messages.return_value.send.return_value.execute.return_value = {
        "id": "msg-sent-1"
    }
    return service


@pytest.fixture
def captured_raw(fake_service):
    """Give tests access to the raw MIME payload handed to the Gmail API."""

    def _raw():
        call = fake_service.users.return_value.drafts.return_value.create.call_args
        return call.kwargs["body"]["message"]["raw"]

    return _raw


# ---------------------------------------------------------------------------
# Message construction
# ---------------------------------------------------------------------------
def test_build_message_sets_headers():
    msg = gmail_service.build_message(
        to="hr@acme.com", subject="Application for AI Intern", body="Hi there,\n\nThanks."
    )
    assert msg["To"] == "hr@acme.com"
    assert msg["Subject"] == "Application for AI Intern"
    assert "Thanks." in msg.get_body(preferencelist=("plain",)).get_content()


def test_build_message_allows_blank_recipient():
    """Rows with no recruiter email must still produce a draft, not an error."""
    msg = gmail_service.build_message(to="", subject="Test", body="Body")
    assert msg["To"] is None


def test_build_message_includes_html_alternative():
    msg = gmail_service.build_message(
        to="hr@acme.com", subject="s", body="Hi **Niviti**, applying for **AI/ML Intern**."
    )
    plain = msg.get_body(preferencelist=("plain",)).get_content()
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "**Niviti**" in plain
    assert "<b>Niviti</b>" in html
    assert "<b>AI/ML Intern</b>" in html


def test_build_message_plain_when_no_markdown():
    msg = gmail_service.build_message(to="a@b.com", subject="s", body="plain text")
    assert "plain text" in msg.get_body(preferencelist=("plain",)).get_content()


def test_build_message_attaches_resume(tmp_path):
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 fake pdf content")

    msg = gmail_service.build_message(
        to="hr@acme.com", subject="s", body="b", attachment_path=str(resume)
    )
    attachments = [p for p in msg.iter_attachments()]
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "resume.pdf"
    assert attachments[0].get_content_type() == "application/pdf"


def test_build_message_rejects_missing_attachment():
    with pytest.raises(gmail_service.GmailError, match="Attachment not found"):
        gmail_service.build_message("a@b.com", "s", "b", attachment_path="/nope/missing.pdf")


def test_build_message_rejects_oversized_attachment(tmp_path, monkeypatch):
    big = tmp_path / "big.pdf"
    big.write_bytes(b"x" * 2048)
    monkeypatch.setattr(gmail_service, "MAX_ATTACHMENT_BYTES", 1024)
    with pytest.raises(gmail_service.GmailError, match="too large"):
        gmail_service.build_message("a@b.com", "s", "b", attachment_path=str(big))


# ---------------------------------------------------------------------------
# Draft creation
# ---------------------------------------------------------------------------
def test_create_draft_succeeds(fake_service):
    with patch.object(gmail_service, "_service", return_value=fake_service):
        result = gmail_service.create_draft("hr@acme.com", "Subject", "Body")

    assert result.ok is True
    assert result.draft_id == "draft-abc123"
    fake_service.users.return_value.drafts.return_value.create.assert_called_once()


def test_create_draft_sends_valid_base64_mime(fake_service, captured_raw):
    with patch.object(gmail_service, "_service", return_value=fake_service):
        gmail_service.create_draft("hr@acme.com", "My Subject", "Hello world")

    decoded = base64.urlsafe_b64decode(captured_raw())
    parsed = message_from_bytes(decoded)
    assert parsed["To"] == "hr@acme.com"
    assert parsed["Subject"] == "My Subject"


def test_create_draft_uses_drafts_not_send(fake_service):
    """The critical safety property: creating a draft never calls send."""
    with patch.object(gmail_service, "_service", return_value=fake_service):
        gmail_service.create_draft("hr@acme.com", "Subject", "Body")

    fake_service.users.return_value.drafts.return_value.create.assert_called_once()
    fake_service.users.return_value.messages.return_value.send.assert_not_called()


def test_create_draft_returns_error_when_not_connected():
    with patch.object(
        gmail_service, "_service", side_effect=gmail_service.GmailError("Gmail is not connected.")
    ):
        result = gmail_service.create_draft("hr@acme.com", "s", "b")

    assert result.ok is False
    assert "not connected" in result.message


def test_create_draft_rejects_completely_empty_email():
    result = gmail_service.create_draft("hr@acme.com", "   ", "  ")
    assert result.ok is False
    assert "empty" in result.message.lower()


def test_create_draft_survives_api_exception(fake_service):
    fake_service.users.return_value.drafts.return_value.create.return_value.execute.side_effect = (
        RuntimeError("boom")
    )
    with patch.object(gmail_service, "_service", return_value=fake_service):
        result = gmail_service.create_draft("hr@acme.com", "s", "b")

    # Must return a failure, not raise — a bad row cannot kill a 50-row batch.
    assert result.ok is False
    assert "boom" in result.message


# ---------------------------------------------------------------------------
# Send safety
# ---------------------------------------------------------------------------
def test_send_refuses_without_explicit_flag(fake_service):
    with patch.object(gmail_service, "_service", return_value=fake_service):
        result = gmail_service.send_email("hr@acme.com", "s", "b")

    assert result.ok is False
    assert "disabled" in result.message.lower()
    fake_service.users.return_value.messages.return_value.send.assert_not_called()


def test_send_requires_a_recipient(fake_service):
    with patch.object(gmail_service, "_service", return_value=fake_service):
        result = gmail_service.send_email("", "s", "b", allow_send=True)

    assert result.ok is False
    fake_service.users.return_value.messages.return_value.send.assert_not_called()


def test_send_works_when_explicitly_allowed(fake_service):
    with patch.object(gmail_service, "_service", return_value=fake_service):
        result = gmail_service.send_email("hr@acme.com", "s", "b", allow_send=True)

    assert result.ok is True
    assert result.draft_id == "msg-sent-1"


# ---------------------------------------------------------------------------
# Error translation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "status,fragment",
    [(401, "reconnect"), (403, "Permission denied"), (429, "rate limit"), (503, "unavailable")],
)
def test_api_errors_become_readable(status, fragment):
    exc = Exception("api failure")
    exc.resp = MagicMock(status=status)
    assert fragment.lower() in gmail_service._friendly_api_error(exc).lower()


def test_draft_url_built_from_id():
    assert "draft-abc123" in gmail_service.draft_url("draft-abc123")
    assert gmail_service.draft_url("") == ""


# ---------------------------------------------------------------------------
# OAuth config
# ---------------------------------------------------------------------------
def test_client_config_requires_credentials(monkeypatch):
    from dataclasses import replace

    from app.config import settings

    stub = replace(settings, google_client_id="", google_client_secret="")
    monkeypatch.setattr(gmail_service, "settings", stub)
    with pytest.raises(gmail_service.GmailError, match="not configured"):
        gmail_service._client_config()


def test_client_config_shape(monkeypatch):
    """`Settings` is a frozen dataclass, so swap in a stub rather than mutating it."""
    from dataclasses import replace

    from app.config import settings

    stub = replace(settings, google_client_id="cid", google_client_secret="secret")
    monkeypatch.setattr(gmail_service, "settings", stub)

    config = gmail_service._client_config()
    assert config["web"]["client_id"] == "cid"
    assert config["web"]["client_secret"] == "secret"
    assert "token_uri" in config["web"]
    # Never serialise a password anywhere in the OAuth payload.
    assert "password" not in json.dumps(config).lower()


def test_exchange_code_rejects_empty_code():
    with pytest.raises(gmail_service.GmailError, match="No authorization code"):
        gmail_service.exchange_code("")
