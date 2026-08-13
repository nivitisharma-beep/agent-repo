"""Gmail page: OAuth connect/disconnect and a draft self-test."""

from __future__ import annotations

import streamlit as st

from app.config import settings
from app.services import gmail_service
from app.ui.common import resume_attachment_path


def render() -> None:
    st.title("Gmail")

    if not settings.google_configured:
        st.error("Google OAuth is not configured.")
        st.markdown(
            """
Add these to your `.env` file and restart the app:

```
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
GOOGLE_REDIRECT_URI=http://localhost:8501/
```

The README has step-by-step instructions for creating the credentials in Google Cloud.
            """
        )
        return

    handle_oauth_callback()

    connected = gmail_service.is_connected()
    if connected:
        _render_connected()
    else:
        _render_disconnected()

    st.divider()
    st.markdown("### Safety")
    st.success(
        "**Create draft: ON · Auto-send: OFF.** This app only ever creates drafts. "
        "Nothing leaves your account until you press send in Gmail yourself."
    )
    st.checkbox(
        "Attach my resume to Gmail drafts",
        key="attach_resume",
        help="Uses the resume file stored when you set up your profile.",
    )
    if st.session_state.get("attach_resume") and not st.session_state.get("resume_path"):
        st.caption("No resume file is stored on disk — drafts will be created without an attachment.")


def handle_oauth_callback() -> None:
    """Consume ?code=... after Google redirects back to the app."""
    params = st.query_params
    code = params.get("code")
    if not code:
        return

    state = params.get("state") or st.session_state.get("oauth_state")
    verifier = st.session_state.get("oauth_code_verifier")
    try:
        gmail_service.exchange_code(code, state=state, code_verifier=verifier)
        st.query_params.clear()
        st.session_state.oauth_state = None
        st.session_state.oauth_code_verifier = None
        st.success("Gmail connected.")
    except gmail_service.GmailError as exc:
        st.query_params.clear()
        st.error(str(exc))
    except Exception as exc:
        st.query_params.clear()
        st.error(f"Unexpected error completing sign-in: {exc}")


def _render_disconnected() -> None:
    st.warning("Gmail is not connected.")
    st.markdown(
        "Connecting uses Google's official OAuth flow. This app requests only the "
        "`gmail.compose` scope, which allows creating drafts. It never sees your password "
        "and cannot read your inbox."
    )

    try:
        auth_url, state, code_verifier = gmail_service.build_authorization_url()
    except gmail_service.GmailError as exc:
        st.error(str(exc))
        return

    # Both values are needed again after Google redirects back. The verifier
    # is the PKCE secret proving this app started the flow.
    st.session_state.oauth_state = state
    st.session_state.oauth_code_verifier = code_verifier
    st.link_button("Connect Gmail", auth_url, type="primary", width="stretch")
    st.caption(
        f"You will be sent to Google, then returned to `{settings.google_redirect_uri}`. "
        "That URI must exactly match one registered in your Google Cloud OAuth client."
    )

    with st.expander("Redirect not working? Use the desktop flow"):
        st.markdown(
            "This opens a browser window from the machine running the app and listens on "
            "`http://localhost:8765/`. It needs a **Desktop app** OAuth client with that "
            "URI registered. Only works when the app runs on your own machine."
        )
        if st.button("Connect via local server"):
            try:
                gmail_service.connect_via_local_server()
                st.success("Gmail connected.")
                st.rerun()
            except gmail_service.GmailError as exc:
                st.error(str(exc))


def _render_connected() -> None:
    st.success("Gmail is connected.")
    st.caption(f"Granted scope: {', '.join(settings.gmail_scopes)}")

    c1, c2 = st.columns(2)
    with c1:
        if st.button("Send a test draft to myself", width="stretch"):
            result = gmail_service.create_draft(
                to="",
                subject="AI Job Agent — test draft",
                body=(
                    "This is a test draft created by AI Job Agent.\n\n"
                    "If you can see this in your Gmail drafts folder, the integration works. "
                    "You can delete it."
                ),
                attachment_path=resume_attachment_path(),
            )
            if result.ok:
                st.success("Test draft created — check your Gmail drafts folder.")
                url = gmail_service.draft_url(result.draft_id)
                if url:
                    st.markdown(f"[Open it in Gmail]({url})")
            else:
                st.error(result.message)
    with c2:
        if st.button("Disconnect Gmail", width="stretch"):
            gmail_service.disconnect()
            st.info("Disconnected. The stored token has been deleted.")
            st.rerun()
