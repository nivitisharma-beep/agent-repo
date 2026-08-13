"""AI Job Agent — Streamlit entry point.

Run with:  streamlit run app/main.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Streamlit executes this file as a script, so the project root is not on
# sys.path by default. Add it before importing anything from `app`.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.database import init_db  # noqa: E402
from app.ui import application, applications, bulk, gmail_page, profile, settings_page  # noqa: E402
from app.ui.common import inject_css, init_session  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)

PAGES = {
    "Profile": profile.render,
    "Bulk Applications": bulk.render,
    "Quick Application": application.render,
    "Applications": applications.render,
    "Gmail": gmail_page.render,
    "Settings": settings_page.render,
}


def main() -> None:
    st.set_page_config(
        page_title="AI Job Agent",
        page_icon="✉️",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_css()

    try:
        init_db()
    except Exception as exc:
        st.error(f"Could not open the database: {exc}")
        st.stop()

    init_session()

    # If Google redirected back to the app root, land the user on the Gmail page.
    if "code" in st.query_params and st.session_state.get("page") != "Gmail":
        st.session_state.page = "Gmail"

    with st.sidebar:
        st.markdown("## ✉️ AI Job Agent")
        st.caption("Resume in. Personalised drafts out.")
        st.divider()

        page = st.radio(
            "Navigation",
            list(PAGES.keys()),
            key="page",
            label_visibility="collapsed",
        )

        st.divider()
        profile_obj = st.session_state.get("profile")
        if profile_obj:
            st.markdown(f"**{profile_obj.name or 'Profile saved'}**")
            st.caption(profile_obj.email or "no email on file")
        else:
            st.caption("No profile yet — start on the Profile page.")

        st.caption(f"Model: `{settings.llm_model}`")
        if not settings.llm_configured:
            st.error("No API key set")

        from app.services import gmail_service  # local import keeps startup fast

        try:
            st.caption("Gmail: " + ("connected ✅" if gmail_service.is_connected() else "not connected"))
        except Exception:
            st.caption("Gmail: unavailable")

    try:
        PAGES[page]()
    except Exception as exc:  # never let one page crash the whole app
        logging.exception("Page '%s' raised", page)
        st.error(f"Something went wrong on this page: {exc}")
        with st.expander("Technical details"):
            import traceback

            st.code(traceback.format_exc(), language="text")


if __name__ == "__main__":
    main()
