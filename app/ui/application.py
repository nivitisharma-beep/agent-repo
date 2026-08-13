"""Quick Application — optional single-company form.

Kept for one-off applications. The Excel workflow is the main path.
"""

from __future__ import annotations

import streamlit as st

from app.agents.graph import run_application
from app.models.schemas import JobInput
from app.services import database as db
from app.services import gmail_service
from app.ui.common import (
    render_critique_block,
    render_match_block,
    require_llm,
    require_profile,
    resume_attachment_path,
    status_pill,
)


def render() -> None:
    st.title("Quick Application")
    st.caption("For a single company. For anything more, use Bulk Applications.")

    if not require_profile():
        return

    with st.form("quick_form"):
        c1, c2 = st.columns(2)
        with c1:
            company = st.text_input("Company name *")
            job_title = st.text_input("Job title", placeholder="Leave blank to infer from the JD")
            recruiter_email = st.text_input("Recruiter / hiring manager email")
            recruiter_name = st.text_input("Recruiter name", placeholder="Leave blank if unknown")
        with c2:
            company_url = st.text_input("Company URL (optional)")
            job_url = st.text_input("Job URL (optional)")
            location = st.text_input("Location (optional)")

        job_description = st.text_area("Job description *", height=220)
        company_description = st.text_area(
            "Company description",
            height=110,
            help="Strongly recommended. Without it the email avoids company-specific claims.",
        )
        additional_context = st.text_area("Additional context (optional)", height=80)

        submitted = st.form_submit_button("Generate email", type="primary", width="stretch")

    if submitted:
        if not company.strip() or not job_description.strip():
            st.error("Company name and job description are both required.")
            return
        if not require_llm():
            return

        job = JobInput(
            company_name=company.strip(),
            job_description=job_description.strip(),
            company_description=company_description.strip(),
            job_title=job_title.strip(),
            recruiter_email=recruiter_email.strip(),
            recruiter_name=recruiter_name.strip(),
            company_url=company_url.strip(),
            job_url=job_url.strip(),
            location=location.strip(),
            additional_context=additional_context.strip(),
        )

        with st.status("Running the pipeline…", expanded=True) as status:
            st.write("Analysing the job description…")
            st.write("Reviewing company context…")
            st.write("Matching against your profile…")
            st.write("Writing and reviewing the email…")
            result = run_application(
                st.session_state.profile, job, st.session_state.get("resume_text", "")
            )
            if result.status == "Failed":
                status.update(label="Pipeline failed", state="error")
            else:
                status.update(label="Done", state="complete")

        if result.status != "Failed":
            try:
                result.db_id = db.save_application(st.session_state.profile_id, result)
            except Exception as exc:
                st.warning(f"Generated, but could not save to the tracker: {exc}")

        st.session_state.quick_result = result
        st.rerun()

    if st.session_state.get("quick_result") is not None:
        st.divider()
        _render_result(st.session_state.quick_result)


def _render_result(result) -> None:
    st.markdown(status_pill(result.status), unsafe_allow_html=True)

    if result.status == "Failed":
        st.error(result.error or "The pipeline failed.")
        return

    render_match_block(result.match)
    st.divider()

    st.markdown("### Generated email")
    key = result.db_id or "quick"
    recipient = st.text_input("To", result.job.recruiter_email, key=f"q_to_{key}")
    subject = st.text_input("Subject", result.email.subject if result.email else "", key=f"q_subj_{key}")
    body = st.text_area("Body", result.email.body if result.email else "", height=400, key=f"q_body_{key}")
    st.caption(f"{len(body.split())} words")
    with st.expander("Preview with formatting"):
        st.markdown(body)

    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("Save edits", width="stretch"):
            if result.email:
                result.email.subject = subject
                result.email.body = body
            result.job.recruiter_email = recipient.strip()
            if result.db_id:
                db.update_email_body(result.db_id, subject, body)
                db.update_recipient(
                    result.db_id, recipient.strip(), result.job.recruiter_name
                )
            st.success("Saved.")
    with c2:
        if st.button("Regenerate", width="stretch"):
            with st.spinner("Regenerating…"):
                new_result = run_application(
                    st.session_state.profile, result.job, st.session_state.get("resume_text", "")
                )
                new_result.db_id = result.db_id
                if new_result.db_id:
                    db.save_application(st.session_state.profile_id, new_result)
                st.session_state.quick_result = new_result
            st.rerun()
    with c3:
        connected = gmail_service.is_connected()
        if st.button(
            "Create Gmail draft", type="primary", width="stretch", disabled=not connected
        ):
            outcome = gmail_service.create_draft(
                to=recipient.strip(), subject=subject, body=body,
                attachment_path=resume_attachment_path(),
            )
            if outcome.ok:
                result.status = "Draft Created"
                if result.db_id:
                    db.update_email_body(result.db_id, subject, body)
                    db.update_recipient(result.db_id, recipient.strip())
                    db.set_gmail_draft(result.db_id, outcome.draft_id, "Created")
                st.success("Draft created in Gmail.")
                url = gmail_service.draft_url(outcome.draft_id)
                if url:
                    st.markdown(f"[Open the draft in Gmail]({url})")
            else:
                st.error(outcome.message)
        if not connected:
            st.caption("Connect Gmail first.")

    st.divider()
    render_critique_block(result.critique)
