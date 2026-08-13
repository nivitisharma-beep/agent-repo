"""Shared Streamlit helpers: session state, styling, and small widgets."""

from __future__ import annotations

from typing import Optional

import streamlit as st

from app.config import settings
from app.models.candidate import CandidateProfile
from app.services import database as db

STATUS_COLORS = {
    "Pending": "#9aa0a6",
    "Processing": "#1a73e8",
    "Generated": "#188038",
    "Needs Review": "#e37400",
    "Draft Created": "#0b8043",
    "Failed": "#d93025",
    "Email Created": "#0b8043",
    "Sent": "#0b8043",
    "Follow-up": "#e37400",
    "Rejected": "#d93025",
    "Interview": "#1a73e8",
    "Offer": "#188038",
}

TRACKER_STATUSES = [
    "Draft Created",
    "Generated",
    "Needs Review",
    "Email Created",
    "Sent",
    "Follow-up",
    "Rejected",
    "Interview",
    "Offer",
    "Failed",
]


def inject_css() -> None:
    st.markdown(
        """
        <style>
          .block-container { padding-top: 2.2rem; max-width: 1150px; }
          .pill {
            display:inline-block; padding:2px 10px; border-radius:999px;
            font-size:0.78rem; font-weight:600; color:#fff; white-space:nowrap;
          }
          .metric-card {
            border:1px solid rgba(128,128,128,.25); border-radius:12px;
            padding:14px 16px; background:rgba(128,128,128,.04);
          }
          .metric-card h3 { margin:0; font-size:1.7rem; }
          .metric-card p { margin:0; font-size:.8rem; opacity:.7; }
          .email-preview {
            white-space:pre-wrap; font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
            font-size:.86rem; line-height:1.5; border:1px solid rgba(128,128,128,.25);
            border-radius:10px; padding:14px; background:rgba(128,128,128,.04);
          }
          .subtle { opacity:.65; font-size:.85rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def status_pill(status: str) -> str:
    color = STATUS_COLORS.get(status, "#5f6368")
    return f'<span class="pill" style="background:{color}">{status}</span>'


def metric_card(value, label: str) -> str:
    return f'<div class="metric-card"><h3>{value}</h3><p>{label}</p></div>'


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
def init_session() -> None:
    defaults = {
        "profile": None,
        "profile_id": None,
        "resume_text": "",
        "resume_path": "",
        "resume_filename": "",
        "draft_profile": None,
        "parsed_excel": None,
        "batch_state": None,
        "quick_result": None,
        "oauth_state": None,
        "oauth_code_verifier": None,
        "allow_auto_send": False,
        "attach_resume": True,
        "page": "Profile",
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)

    if st.session_state.profile is None:
        loaded = db.get_active_profile()
        if loaded:
            st.session_state.profile_id, st.session_state.profile = loaded
            resume = db.get_active_resume(st.session_state.profile_id)
            if resume:
                st.session_state.resume_text = resume.raw_text
                st.session_state.resume_path = resume.file_path
                st.session_state.resume_filename = resume.filename


def current_profile() -> Optional[CandidateProfile]:
    return st.session_state.get("profile")


def require_profile() -> bool:
    """Guard for pages that need a saved profile. Returns True if present."""
    if current_profile() is None:
        st.warning(
            "You need a candidate profile first. Go to **Profile** and upload your resume — "
            "you only ever do this once."
        )
        return False
    return True


def require_llm() -> bool:
    if not settings.llm_configured:
        st.error(
            "No LLM API key found. Add `OPENAI_API_KEY` to your `.env` file and restart the app. "
            "See the **Settings** page for details."
        )
        return False
    return True


def resume_attachment_path() -> Optional[str]:
    if not st.session_state.get("attach_resume"):
        return None
    path = st.session_state.get("resume_path")
    return path or None


def score_bar(score: int) -> None:
    st.progress(min(max(score, 0), 100) / 100)


def render_match_block(match) -> None:
    """Render a MatchAnalysis in a consistent way across pages."""
    if match is None:
        st.info("No match analysis available.")
        return

    st.markdown(f"### Match score: {match.match_score}%")
    score_bar(match.match_score)
    if match.score_rationale:
        st.caption(match.score_rationale)

    if match.skill_breakdown:
        icons = {"strong": "✅", "partial": "🟡", "missing": "❌"}
        labels = {"strong": "Strong", "partial": "Partial", "missing": "Missing"}
        rows = [
            {
                "": icons.get(s.level, "•"),
                "Skill": s.skill,
                "Level": labels.get(s.level, s.level.title()),
                "Evidence": s.evidence or "—",
            }
            for s in match.skill_breakdown
        ]
        st.dataframe(rows, width="stretch", hide_index=True)
    else:
        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown("**Strong**")
            for s in match.strong_matches or ["—"]:
                st.markdown(f"✅ {s}")
        with c2:
            st.markdown("**Partial**")
            for s in match.partial_matches or ["—"]:
                st.markdown(f"🟡 {s}")
        with c3:
            st.markdown("**Missing**")
            for s in match.missing_requirements or ["—"]:
                st.markdown(f"❌ {s}")

    if match.recommended_points_to_highlight:
        with st.expander("Points the email should highlight"):
            for p in match.recommended_points_to_highlight:
                st.markdown(f"- {p}")


def render_critique_block(critique) -> None:
    if critique is None:
        st.info("This email was not reviewed.")
        return

    if critique.approved:
        st.success(f"Approved by the reviewer (average {critique.average()}/10).")
    else:
        st.warning(
            f"Flagged for review (average {critique.average()}/10). "
            "Read the issues below before creating a draft."
        )

    cols = st.columns(4)
    for idx, (label, value) in enumerate(critique.scores().items()):
        with cols[idx % 4]:
            st.metric(label, f"{value}/10")

    if critique.unsupported_claims:
        st.error("**Possibly unsupported claims — verify these against your resume:**")
        for claim in critique.unsupported_claims:
            st.markdown(f"- “{claim}”")

    if critique.issues:
        with st.expander(f"Reviewer issues ({len(critique.issues)})"):
            for issue in critique.issues:
                st.markdown(f"- {issue}")

    if critique.suggested_changes:
        with st.expander("Suggested changes"):
            for change in critique.suggested_changes:
                st.markdown(f"- {change}")
