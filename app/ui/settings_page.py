"""Settings — read-only view of configuration plus the auto-send opt-in."""

from __future__ import annotations

import streamlit as st

from app.config import settings
from app.services import database as db


def _mask(value: str) -> str:
    if not value:
        return "not set"
    return f"{value[:6]}…{value[-4:]}" if len(value) > 12 else "set"


def render() -> None:
    st.title("Settings")
    st.caption("Configuration is read from `.env`. Edit that file and restart the app to change it.")

    st.markdown("### Model")
    c1, c2 = st.columns(2)
    with c1:
        st.metric("Model", settings.llm_model)
        st.metric("Temperature", settings.llm_temperature)
    with c2:
        st.metric("Endpoint", settings.openai_base_url.replace("https://", ""))
        st.metric("API key", _mask(settings.openai_api_key))
    if not settings.llm_configured:
        st.error("`OPENAI_API_KEY` is not set — nothing will generate until it is.")

    st.markdown("### Rate limiting")
    c1, c2 = st.columns(2)
    if settings.llm_tokens_per_minute > 0:
        c1.metric("Token budget", f"{settings.llm_tokens_per_minute:,}/min")
        c2.metric("Retries", settings.llm_max_retries)
        st.caption(
            "Requests wait for budget before being sent, so free-tier limits are "
            "respected instead of producing 429 errors. Large batches will be slower."
        )
    else:
        c1.metric("Token budget", "unlimited")
        c2.metric("Retries", settings.llm_max_retries)
        st.caption(
            "No token throttle is set. If you see 429 rate-limit errors, set "
            "`LLM_TOKENS_PER_MINUTE` in .env to just below your provider's limit "
            "(e.g. 10000 for Groq's free tier)."
        )

    st.markdown("### Pipeline")
    c1, c2, c3 = st.columns(3)
    c1.metric("Concurrency", settings.max_concurrent_applications)
    c2.metric("Max revisions", settings.max_revisions)
    c3.metric("Approval threshold", f"{settings.critic_approval_threshold}/10")
    st.caption(
        f"Emails target {settings.email_min_words}–{settings.email_max_words} words. "
        f"Web research is {'ON' if settings.enable_web_research else 'OFF'} — when off, the "
        "Company Description column is the only source of company context."
    )

    st.markdown("### Google")
    c1, c2 = st.columns(2)
    c1.metric("Client ID", _mask(settings.google_client_id))
    c2.metric("Redirect URI", settings.google_redirect_uri)

    st.markdown("### Storage")
    st.code(settings.sqlalchemy_url, language=None)
    st.caption(f"Resumes are stored in `{settings.resume_dir}`.")

    st.divider()
    st.markdown("### Automatic sending")
    st.warning(
        "This app creates drafts by design. Automatic sending is a separate, deliberate "
        "choice — a wrong email cannot be unsent."
    )
    allow = st.checkbox(
        "Allow automatic sending", value=st.session_state.get("allow_auto_send", False)
    )
    if allow and not st.session_state.get("allow_auto_send"):
        st.error("Confirm you understand emails will be sent immediately, with no draft step.")
        if st.button("I understand — enable automatic sending"):
            st.session_state.allow_auto_send = True
            st.rerun()
    elif not allow and st.session_state.get("allow_auto_send"):
        st.session_state.allow_auto_send = False
        st.rerun()

    if st.session_state.get("allow_auto_send"):
        st.error("Automatic sending is ENABLED.")

    st.divider()
    st.markdown("### Danger zone")
    with st.expander("Delete my profile and start over"):
        st.caption("This deletes the profile, its resumes and every tracked application.")
        if st.button("Delete everything", type="secondary"):
            pid = st.session_state.get("profile_id")
            if pid:
                db.delete_profile(pid)
            for key in ("profile", "profile_id", "resume_text", "resume_path",
                        "resume_filename", "batch_state", "parsed_excel", "quick_result"):
                st.session_state[key] = None if key != "resume_text" else ""
            st.success("Deleted.")
            st.rerun()
