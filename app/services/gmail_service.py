"""Gmail integration via the official Gmail API + Google OAuth 2.0.

No Selenium, no browser automation, no password, no scraping.

Default behaviour is DRAFT ONLY. `send_email` exists but refuses to run unless
`allow_send=True` is passed explicitly by the caller, which the UI only does
behind an opt-in checkbox plus a confirmation.

Token storage: the OAuth token JSON (refresh + access token) is kept in the
`oauth_credentials` table. The user's password is never seen or stored.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Optional, Sequence

from app.config import settings
from app.services import database as db

logger = logging.getLogger(__name__)

# Google may return additional scopes (e.g. openid); don't hard-fail on that.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # Gmail's practical limit is ~25MB total


class GmailError(Exception):
    """Any recoverable Gmail/OAuth problem, with a user-readable message."""


@dataclass
class DraftResult:
    ok: bool
    draft_id: str = ""
    message: str = ""


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------
def _client_config() -> dict:
    if not settings.google_configured:
        raise GmailError(
            "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and "
            "GOOGLE_CLIENT_SECRET in your .env file."
        )
    return {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }


def _build_flow(state: Optional[str] = None, code_verifier: Optional[str] = None):
    try:
        from google_auth_oauthlib.flow import Flow
    except ImportError as exc:  # pragma: no cover
        raise GmailError(
            "google-auth-oauthlib is not installed. Run: pip install -r requirements.txt"
        ) from exc

    flow = Flow.from_client_config(
        _client_config(), scopes=list(settings.gmail_scopes), state=state
    )
    flow.redirect_uri = settings.google_redirect_uri
    if code_verifier:
        # Reusing the verifier generated when the auth URL was built. Without
        # it Google rejects the exchange with "Missing code verifier", because
        # authorization_url() sent a PKCE challenge derived from it.
        flow.code_verifier = code_verifier
    return flow


# ---------------------------------------------------------------------------
# Pending-flow storage
#
# The PKCE verifier is created when the auth URL is built and needed again
# after Google redirects back. Streamlit session state normally survives that
# round trip, but a browser reload or a fresh session would lose it, so it is
# also mirrored to a small local file.
# ---------------------------------------------------------------------------
def _pending_path() -> Path:
    return settings.data_dir / ".oauth_pending.json"


def _save_pending(state: str, code_verifier: str) -> None:
    try:
        settings.ensure_dirs()
        _pending_path().write_text(
            json.dumps({"state": state, "code_verifier": code_verifier}),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.info("Could not persist pending OAuth flow: %s", exc)


def _load_pending() -> dict:
    try:
        path = _pending_path()
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.info("Could not read pending OAuth flow: %s", exc)
    return {}


def _clear_pending() -> None:
    try:
        _pending_path().unlink(missing_ok=True)
    except OSError:
        pass


def build_authorization_url() -> tuple[str, str, str]:
    """Return (auth_url, state, code_verifier) for the redirect-based flow.

    The verifier must be handed back to `exchange_code` after the redirect.
    """
    flow = _build_flow()
    auth_url, state = flow.authorization_url(
        access_type="offline",       # we need a refresh token
        include_granted_scopes="true",
        prompt="consent",            # force refresh_token on repeat connects
    )
    code_verifier = getattr(flow, "code_verifier", "") or ""
    _save_pending(state, code_verifier)
    return auth_url, state, code_verifier


def exchange_code(
    code: str,
    state: Optional[str] = None,
    account: str = "default",
    code_verifier: Optional[str] = None,
) -> None:
    """Exchange the ?code= from the OAuth callback for tokens and store them."""
    if not code:
        raise GmailError("No authorization code was provided.")

    pending = _load_pending()
    verifier = code_verifier or pending.get("code_verifier") or None
    state = state or pending.get("state") or None

    flow = _build_flow(state=state, code_verifier=verifier)
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        detail = str(exc)
        if "code verifier" in detail.lower():
            raise GmailError(
                "Google sign-in could not be completed because the security "
                "verifier from the start of the flow was lost. Click Connect "
                "Gmail again and complete it in the same browser tab without "
                "reloading the page."
            ) from exc
        raise GmailError(
            "Could not complete Google sign-in. This usually means the code was "
            "already used, has expired, or GOOGLE_REDIRECT_URI does not exactly "
            f"match the one registered in Google Cloud. Details: {detail}"
        ) from exc

    creds = flow.credentials
    db.save_credentials(creds.to_json(), settings.gmail_scopes, account=account)
    _clear_pending()


def connect_via_local_server(port: int = 8765, account: str = "default") -> None:
    """Fallback desktop flow: spins up a temporary local server and opens a browser.

    Requires an 'installed'/'Desktop app' OAuth client, and
    http://localhost:<port>/ registered as a redirect URI.
    """
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:  # pragma: no cover
        raise GmailError("google-auth-oauthlib is not installed.") from exc

    config = _client_config()
    installed = {"installed": config["web"]}
    flow = InstalledAppFlow.from_client_config(installed, scopes=list(settings.gmail_scopes))
    try:
        creds = flow.run_local_server(port=port, prompt="consent", open_browser=True)
    except Exception as exc:
        raise GmailError(f"Local OAuth flow failed: {exc}") from exc
    db.save_credentials(creds.to_json(), settings.gmail_scopes, account=account)


def load_credentials(account: str = "default"):
    """Return valid Credentials, refreshing if needed, or None."""
    raw = db.load_credentials(account=account)
    if not raw:
        return None

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError as exc:  # pragma: no cover
        raise GmailError("google-auth is not installed.") from exc

    try:
        creds = Credentials.from_authorized_user_info(
            __import__("json").loads(raw), list(settings.gmail_scopes)
        )
    except Exception as exc:
        logger.warning("Stored Google token is unreadable: %s", exc)
        return None

    if creds.valid:
        return creds

    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            db.save_credentials(creds.to_json(), settings.gmail_scopes, account=account)
            return creds
        except Exception as exc:
            logger.warning("Token refresh failed: %s", exc)
            raise GmailError(
                "Your Google session has expired and could not be refreshed. "
                "Please disconnect and connect Gmail again."
            ) from exc

    return None


def is_connected(account: str = "default") -> bool:
    try:
        return load_credentials(account=account) is not None
    except GmailError:
        return False


def disconnect(account: str = "default") -> None:
    db.clear_credentials(account=account)
    _clear_pending()


# ---------------------------------------------------------------------------
# Gmail API
# ---------------------------------------------------------------------------
def _service(account: str = "default"):
    creds = load_credentials(account=account)
    if creds is None:
        raise GmailError("Gmail is not connected. Go to the Gmail page and click Connect Gmail.")
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:  # pragma: no cover
        raise GmailError("google-api-python-client is not installed.") from exc
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def build_message(
    to: str,
    subject: str,
    body: str,
    attachment_path: Optional[str] = None,
    cc: Sequence[str] = (),
) -> EmailMessage:
    message = EmailMessage()
    if to:
        message["To"] = to
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject or ""
    message.set_content(body or "")

    html = _markdown_to_html(body or "")
    if html:
        message.add_alternative(html, subtype="html")

    if attachment_path:
        path = Path(attachment_path)
        if not path.exists():
            raise GmailError(f"Attachment not found: {path.name}")
        data = path.read_bytes()
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise GmailError(f"Attachment '{path.name}' is too large to attach.")
        ctype, _ = mimetypes.guess_type(str(path))
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)

    return message


def _markdown_to_html(text: str) -> str:
    import re

    html = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html)
    html = re.sub(r"__(.+?)__", r"<b>\1</b>", html)
    html = html.replace("\n\n", "</p><p>").replace("\n", "<br>")
    return f"<p>{html}</p>" if html else ""


def _encode(message: EmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def create_draft(
    to: str,
    subject: str,
    body: str,
    attachment_path: Optional[str] = None,
    account: str = "default",
) -> DraftResult:
    """Create a Gmail draft. Never sends. Returns a DraftResult instead of raising
    for expected failures, so bulk runs can continue past a bad row."""
    if not subject.strip() and not body.strip():
        return DraftResult(False, message="Email subject and body are both empty.")

    try:
        service = _service(account=account)
        message = build_message(to, subject, body, attachment_path)
        created = (
            service.users()
            .drafts()
            .create(userId="me", body={"message": {"raw": _encode(message)}})
            .execute()
        )
        draft_id = created.get("id", "")
        return DraftResult(True, draft_id=draft_id, message="Draft created in Gmail.")
    except GmailError as exc:
        return DraftResult(False, message=str(exc))
    except Exception as exc:
        return DraftResult(False, message=_friendly_api_error(exc))


def send_email(
    to: str,
    subject: str,
    body: str,
    attachment_path: Optional[str] = None,
    account: str = "default",
    allow_send: bool = False,
) -> DraftResult:
    """Send immediately. Guarded: `allow_send` must be explicitly True."""
    if not allow_send:
        return DraftResult(
            False,
            message=(
                "Automatic sending is disabled. Enable 'Allow automatic sending' in "
                "Settings and confirm before using this."
            ),
        )
    if not to.strip():
        return DraftResult(False, message="No recipient address — cannot send.")

    try:
        service = _service(account=account)
        message = build_message(to, subject, body, attachment_path)
        sent = (
            service.users()
            .messages()
            .send(userId="me", body={"raw": _encode(message)})
            .execute()
        )
        return DraftResult(True, draft_id=sent.get("id", ""), message="Email sent.")
    except GmailError as exc:
        return DraftResult(False, message=str(exc))
    except Exception as exc:
        return DraftResult(False, message=_friendly_api_error(exc))


def draft_url(draft_id: str) -> str:
    return f"https://mail.google.com/mail/u/0/#drafts?compose={draft_id}" if draft_id else ""


def _friendly_api_error(exc: Exception) -> str:
    status = getattr(getattr(exc, "resp", None), "status", None)
    text = str(exc)
    if status == 401:
        return "Google rejected the credentials (401). Please reconnect Gmail."
    if status == 403:
        if "insufficient" in text.lower() or "scope" in text.lower():
            return (
                "Permission denied (403): the granted scope does not allow creating "
                "drafts. Disconnect and reconnect Gmail, accepting all requested permissions."
            )
        return "Permission denied by Gmail (403). Check that the Gmail API is enabled."
    if status == 429:
        return "Gmail rate limit reached (429). Wait a moment and retry the remaining rows."
    if status and status >= 500:
        return f"Gmail is temporarily unavailable ({status}). Please retry."
    return f"Gmail draft creation failed: {text}"
