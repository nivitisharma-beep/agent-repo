"""Applications tracker — everything ever generated, with editable status."""

from __future__ import annotations

import json

import streamlit as st

from app.models.schemas import EmailCritique, JobAnalysis, MatchAnalysis
from app.services import database as db
from app.services import gmail_service
from app.ui.common import (
    TRACKER_STATUSES,
    render_critique_block,
    render_match_block,
    resume_attachment_path,
    status_pill,
)


def render() -> None:
    st.title("Applications")

    rows = db.list_applications()
    if not rows:
        st.info("Nothing here yet. Generate some emails on the Bulk Applications page.")
        return

    cols = st.columns(4)
    cols[0].metric("Total", len(rows))
    cols[1].metric("Gmail drafts", sum(1 for r in rows if r["gmail_draft_id"]))
    cols[2].metric("Needs review", sum(1 for r in rows if r["status"] == "Needs Review"))
    avg = sum(r["match_score"] for r in rows) / len(rows)
    cols[3].metric("Avg match", f"{avg:.0f}%")

    f1, f2 = st.columns([2, 3])
    with f1:
        statuses = sorted({r["status"] for r in rows})
        chosen = st.multiselect("Filter by status", statuses, default=statuses)
    with f2:
        query = st.text_input("Search company or role", "")

    filtered = [
        r
        for r in rows
        if r["status"] in chosen
        and (
            not query.strip()
            or query.lower() in r["company"].lower()
            or query.lower() in (r["role"] or "").lower()
        )
    ]

    st.dataframe(
        [
            {
                "ID": r["id"],
                "Company": r["company"],
                "Role": r["role"] + (" (inferred)" if r["role_inferred"] else ""),
                "Recruiter": r.get("recipient_name") or "—",
                "Recipient": r["recipient_email"] or "Not specified",
                "Match": f"{r['match_score']:.0f}%",
                "Status": r["status"],
                "Gmail": r["gmail_status"],
                "Date": r["created_at"].strftime("%Y-%m-%d %H:%M") if r["created_at"] else "",
            }
            for r in filtered
        ],
        width="stretch",
        hide_index=True,
    )

    if not filtered:
        return

    st.divider()
    labels = [f"#{r['id']} — {r['company']} ({r['role'] or 'role unknown'})" for r in filtered]
    choice = st.selectbox("Open an application", labels)
    _detail(filtered[labels.index(choice)])


def _detail(row: dict) -> None:
    st.markdown(f"## {row['company']}")
    st.markdown(status_pill(row["status"]), unsafe_allow_html=True)
    st.caption(
        f"{row['role'] or 'Role unknown'} · match {row['match_score']:.0f}% · "
        f"created {row['created_at'].strftime('%d %b %Y, %H:%M') if row['created_at'] else '—'}"
    )

    if row["error"]:
        st.error(row["error"])

    tab_email, tab_match, tab_review, tab_source = st.tabs(
        ["Email", "Match", "Reviewer", "Source data"]
    )

    with tab_email:
        rc1, rc2 = st.columns(2)
        with rc1:
            recipient = st.text_input("To", row["recipient_email"], key=f"t_to_{row['id']}")
        with rc2:
            recruiter_name = st.text_input(
                "Recruiter name", row.get("recipient_name", ""), key=f"t_rn_{row['id']}"
            )
        subject = st.text_input("Subject", row["subject"], key=f"t_sub_{row['id']}")
        body = st.text_area("Body", row["body"], height=360, key=f"t_body_{row['id']}")
        st.caption(f"{len(body.split())} words")
        with st.expander("Preview with formatting"):
            st.markdown(body)

        c1, c2, c3 = st.columns(3)
        with c1:
            if st.button("Save edits", width="stretch", key=f"t_save_{row['id']}"):
                db.update_email_body(row["id"], subject, body)
                db.update_recipient(row["id"], recipient.strip(), recruiter_name.strip())
                st.success("Saved.")
                st.rerun()
        with c2:
            connected = gmail_service.is_connected()
            label = "Update Gmail draft" if row["gmail_draft_id"] else "Create Gmail draft"
            if st.button(
                label, type="primary", width="stretch",
                disabled=not connected, key=f"t_draft_{row['id']}",
            ):
                db.update_email_body(row["id"], subject, body)
                db.update_recipient(row["id"], recipient.strip(), recruiter_name.strip())
                outcome = gmail_service.create_draft(
                    to=recipient.strip(), subject=subject, body=body,
                    attachment_path=resume_attachment_path(),
                )
                if outcome.ok:
                    db.set_gmail_draft(row["id"], outcome.draft_id, "Created")
                    st.success("Draft created in Gmail.")
                    st.rerun()
                else:
                    st.error(outcome.message)
        with c3:
            new_status = st.selectbox(
                "Status",
                TRACKER_STATUSES,
                index=TRACKER_STATUSES.index(row["status"]) if row["status"] in TRACKER_STATUSES else 0,
                key=f"t_status_{row['id']}",
            )
            if new_status != row["status"]:
                db.set_application_status(row["id"], new_status)
                st.rerun()

        if row["gmail_draft_id"]:
            url = gmail_service.draft_url(row["gmail_draft_id"])
            st.markdown(f"[Open this draft in Gmail]({url})")

        st.divider()
        if st.button("Delete this application", key=f"t_del_{row['id']}"):
            db.delete_application(row["id"])
            st.rerun()

    with tab_match:
        render_match_block(_parse(row["match_json"], MatchAnalysis))

    with tab_review:
        render_critique_block(_parse(row["critique_json"], EmailCritique))

    with tab_source:
        analysis = _parse(row["job_analysis_json"], JobAnalysis)
        if analysis:
            st.markdown("**Required:** " + (", ".join(analysis.required_skills) or "—"))
            st.markdown("**Preferred:** " + (", ".join(analysis.preferred_skills) or "—"))
        with st.expander("Job description"):
            st.text(row["job_description"] or "—")
        with st.expander("Company description"):
            st.text(row["company_description"] or "—")


def _parse(raw: str, model):
    if not raw or raw == "{}":
        return None
    try:
        return model.model_validate(json.loads(raw))
    except Exception:
        return None
