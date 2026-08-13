"""Bulk Applications — the primary input interface.

Upload jobs.xlsx → validate → preview → process → review → create Gmail drafts.
"""

from __future__ import annotations

import time

import streamlit as st

from app.config import settings
from app.services import database as db
from app.services import gmail_service
from app.services.batch import estimate_batch, process_batch, retry_failed
from app.services.excel_export import build_template_workbook, build_workbook
from app.services.excel_parser import ExcelParseError, parse_excel, preview_table
from app.ui.common import (
    render_critique_block,
    render_match_block,
    require_llm,
    require_profile,
    resume_attachment_path,
    status_pill,
)


def render() -> None:
    st.title("Bulk Applications")
    st.caption("Upload a spreadsheet of jobs. One email per row, reviewed before anything is sent.")

    if not require_profile():
        return

    _upload_section()

    if st.session_state.get("parsed_excel") is not None:
        st.divider()
        _validation_section()

    if st.session_state.get("batch_state") is not None:
        st.divider()
        _results_section()


# ---------------------------------------------------------------------------
def _upload_section() -> None:
    c1, c2 = st.columns([3, 1])
    with c1:
        uploaded = st.file_uploader("Jobs spreadsheet (.xlsx)", type=["xlsx", "xlsm"], key="xlsx_uploader")
    with c2:
        st.download_button(
            "Download template",
            data=build_template_workbook(),
            file_name="jobs_template.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch",
        )

    st.caption(
        "Minimum columns: **Company Name**, **Job Description**, **Company Description**. "
        "Optional: Job Title, Recruiter Email, Company URL, Job URL, Location, Additional Context. "
        "Header names are matched loosely — 'JD', 'Organisation', 'About the company' all work."
    )

    if uploaded is None:
        return

    if st.button("Validate spreadsheet", type="primary"):
        try:
            parsed = parse_excel(uploaded.getvalue())
        except ExcelParseError as exc:
            st.error(str(exc))
            st.session_state.parsed_excel = None
            return
        except Exception as exc:
            st.error(f"Unexpected error reading the spreadsheet: {exc}")
            st.session_state.parsed_excel = None
            return

        st.session_state.parsed_excel = parsed
        st.session_state.batch_state = None
        st.rerun()


# ---------------------------------------------------------------------------
def _validation_section() -> None:
    parsed = st.session_state.parsed_excel

    st.markdown("### Spreadsheet validated")
    cols = st.columns(4)
    cols[0].metric("Unique rows", parsed.unique_count)
    cols[1].metric("Duplicates", parsed.duplicate_count)
    cols[2].metric("Blank rows skipped", parsed.skipped_empty_rows)
    cols[3].metric("Header row", parsed.header_row_index)

    with st.expander("Detected columns", expanded=True):
        pretty = {
            "company_name": "Company Name",
            "job_description": "Job Description",
            "company_description": "Company Description",
            "job_title": "Job Title",
            "recruiter_email": "Recruiter Email",
            "recruiter_name": "Recruiter Name",
            "company_url": "Company URL",
            "job_url": "Job URL",
            "location": "Location",
            "additional_context": "Additional Context",
        }
        for canonical, header in parsed.detected_columns.items():
            st.markdown(f"✓ **{pretty.get(canonical, canonical)}** ← *{header}*")
        if parsed.unmapped_columns:
            st.caption("Ignored columns: " + ", ".join(parsed.unmapped_columns))

    if parsed.incomplete_rows:
        with st.expander(f"{len(parsed.incomplete_rows)} row(s) with missing optional data"):
            for row_num, missing in parsed.incomplete_rows:
                st.markdown(f"- Row {row_num}: missing {', '.join(missing)}")
            st.caption(
                "Rows missing a Company Description are still processed — the email will "
                "avoid company-specific claims rather than invent them."
            )

    st.markdown("#### Preview")
    st.dataframe(preview_table(parsed.rows, limit=12), width="stretch", hide_index=True)

    include_duplicates = False
    if parsed.duplicate_count:
        st.warning(f"{parsed.duplicate_count} duplicate row(s) detected (same company + job title).")
        choice = st.radio(
            "How should duplicates be handled?",
            ["Skip duplicates", "Process duplicates"],
            horizontal=True,
            key="dupe_choice",
        )
        include_duplicates = choice == "Process duplicates"

    rows = parsed.all_rows(include_duplicates)
    estimate = estimate_batch(rows)

    st.markdown("#### Cost estimate")
    st.info(
        f"**{estimate.row_count} applications** → about "
        f"{estimate.llm_calls_min} LLM calls, up to {estimate.llm_calls_max} if the "
        f"reviewer requests revisions.\n\n"
        f"Per row: 1 job analysis · 1 company analysis · 1 resume match · "
        f"1 email · 1 critique. Your profile is parsed once and reused — never re-parsed."
    )

    c1, c2 = st.columns([1, 3])
    with c1:
        workers = st.number_input(
            "Concurrency", 1, 8, settings.max_concurrent_applications, key="workers"
        )
    with c2:
        st.caption(
            f"Rows are processed {workers} at a time with exponential backoff on rate limits. "
            "Lower this if your provider is strict."
        )

    if not require_llm():
        return

    if st.button(f"Process {len(rows)} applications", type="primary", width="stretch"):
        _run_batch(rows, int(workers))


def _run_batch(rows, workers: int) -> None:
    profile = st.session_state.profile
    profile_id = st.session_state.profile_id
    resume_text = st.session_state.get("resume_text", "")

    progress_bar = st.progress(0.0, text="Starting…")
    log = st.empty()
    lines: list[str] = []

    def on_progress(done: int, total: int, result) -> None:
        pct = done / total
        progress_bar.progress(pct, text=f"{done} / {total} completed ({pct:.0%})")
        icon = {"Generated": "✓", "Needs Review": "⚠", "Failed": "✗"}.get(result.status, "•")
        lines.append(f"{icon} {result.job.company_name} — {result.status}")
        log.code("\n".join(lines[-14:]), language=None)

    with st.spinner("Processing applications…"):
        batch = process_batch(
            profile=profile,
            profile_id=profile_id,
            rows=rows,
            resume_text=resume_text,
            max_workers=workers,
            progress=on_progress,
        )

    progress_bar.progress(1.0, text="Done")
    st.session_state.batch_state = batch
    st.rerun()


# ---------------------------------------------------------------------------
def _results_section() -> None:
    batch = st.session_state.batch_state
    results = batch.results

    st.markdown("### Results")
    generated = [r for r in results if r.status == "Generated"]
    review = [r for r in results if r.status == "Needs Review"]
    failed = [r for r in results if r.status == "Failed"]
    drafted = [r for r in results if r.status == "Draft Created"]

    cols = st.columns(4)
    cols[0].metric("Approved", len(generated))
    cols[1].metric("Needs review", len(review))
    cols[2].metric("Failed", len(failed))
    cols[3].metric("Gmail drafts", len(drafted))

    table = []
    for idx, r in enumerate(results, start=1):
        table.append(
            {
                "#": idx,
                "Company": r.job.company_name,
                "Role": r.job.job_title or (r.job_analysis.role if r.job_analysis else ""),
                "Match": f"{r.match_score}%",
                "Email": "✓" if r.email and r.email.body else "—",
                "Status": r.status,
                "Recruiter": r.job.recruiter_name or "—",
                "Recipient": r.job.recruiter_email or "Not specified",
                "Error": (r.error[:60] + "…") if len(r.error) > 60 else r.error,
            }
        )
    st.dataframe(table, width="stretch", hide_index=True)

    if failed:
        if st.button(f"Retry {len(failed)} failed row(s)"):
            _retry(batch)

    st.divider()
    _gmail_actions(results)

    st.divider()
    _inspector(results)

    st.divider()
    st.download_button(
        "Download processed spreadsheet",
        data=build_workbook(results, _gmail_status_map(results)),
        file_name="applications_processed.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        width="stretch",
    )


def _retry(batch) -> None:
    progress_bar = st.progress(0.0, text="Retrying…")

    def on_progress(done: int, total: int, result) -> None:
        progress_bar.progress(done / total, text=f"{done} / {total}")

    with st.spinner("Retrying failed rows…"):
        retry_failed(
            profile=st.session_state.profile,
            profile_id=st.session_state.profile_id,
            previous=batch,
            resume_text=st.session_state.get("resume_text", ""),
            progress=on_progress,
        )
    st.session_state.batch_state = batch
    st.rerun()


def _gmail_status_map(results) -> dict[int, str]:
    stored = {a["id"]: a.get("gmail_status", "Not created") for a in db.list_applications()}
    return {r.db_id: stored.get(r.db_id, "Not created") for r in results if r.db_id}


def _gmail_actions(results) -> None:
    st.markdown("### Create Gmail drafts")

    if not gmail_service.is_connected():
        st.warning("Gmail is not connected. Open the **Gmail** page to connect it first.")
        return

    eligible = [r for r in results if r.email and r.email.body.strip() and r.status != "Failed"]
    with_recipient = [r for r in eligible if r.job.recruiter_email.strip()]
    without_recipient = [r for r in eligible if not r.job.recruiter_email.strip()]

    st.caption(
        f"{len(with_recipient)} of {len(eligible)} generated emails have a recipient address. "
        "Drafts are created, never sent — you send them yourself from Gmail."
    )

    if without_recipient:
        st.info(
            f"{len(without_recipient)} row(s) have no recruiter email. No address will be "
            "guessed. Add one in the inspector below, or create the draft without a "
            "recipient and fill it in inside Gmail."
        )

    scope = st.radio(
        "Which drafts?",
        ["Only rows with a recipient", "All generated rows (blank To: where unknown)"],
        key="draft_scope",
    )
    only_approved = st.checkbox("Skip emails flagged 'Needs Review'", value=True)

    targets = with_recipient if scope.startswith("Only") else eligible
    if only_approved:
        targets = [r for r in targets if r.status != "Needs Review"]

    if st.button(
        f"Create {len(targets)} Gmail draft(s)", type="primary", disabled=not targets
    ):
        _create_drafts(targets)


def _create_drafts(targets) -> None:
    attachment = resume_attachment_path()
    bar = st.progress(0.0, text="Creating drafts…")
    ok, fail = 0, 0
    messages: list[str] = []

    for i, result in enumerate(targets, start=1):
        outcome = gmail_service.create_draft(
            to=result.job.recruiter_email,
            subject=result.email.subject,
            body=result.email.body,
            attachment_path=attachment,
        )
        if outcome.ok:
            ok += 1
            result.status = "Draft Created"
            if result.db_id:
                db.set_gmail_draft(result.db_id, outcome.draft_id, "Created")
            messages.append(f"✓ {result.job.company_name}")
        else:
            fail += 1
            if result.db_id:
                db.set_gmail_draft(result.db_id, "", f"Failed: {outcome.message}")
            messages.append(f"✗ {result.job.company_name} — {outcome.message}")

        bar.progress(i / len(targets), text=f"{i} / {len(targets)}")
        time.sleep(0.12)  # gentle pacing against Gmail per-user rate limits

    bar.progress(1.0, text="Done")
    if ok:
        st.success(f"{ok} draft(s) created in Gmail. Open Gmail to review and send.")
    if fail:
        st.error(f"{fail} draft(s) failed.")
    with st.expander("Details", expanded=bool(fail)):
        st.code("\n".join(messages), language=None)


# ---------------------------------------------------------------------------
def _inspector(results) -> None:
    st.markdown("### Inspect and edit an application")

    labels = [
        f"{i + 1}. {r.job.company_name} — {r.status} ({r.match_score}%)"
        for i, r in enumerate(results)
    ]
    choice = st.selectbox("Application", labels, key="bulk_inspect")
    result = results[labels.index(choice)]

    st.markdown(status_pill(result.status), unsafe_allow_html=True)
    if result.error:
        st.error(result.error)
        return

    tab_email, tab_match, tab_review, tab_job = st.tabs(
        ["Email", "Match", "Reviewer", "Job analysis"]
    )

    with tab_email:
        if not result.email:
            st.info("No email was generated for this row.")
        else:
            rc1, rc2 = st.columns([1, 1])
            with rc1:
                recipient = st.text_input(
                    "To", result.job.recruiter_email,
                    key=f"to_{result.db_id or id(result)}",
                    placeholder="Not specified — add an address before drafting",
                )
            with rc2:
                recruiter_name = st.text_input(
                    "Recruiter name", result.job.recruiter_name,
                    key=f"rn_{result.db_id or id(result)}",
                    placeholder="Blank = greet with 'Hi there,'",
                    help="Changing this only affects future regenerations, "
                         "not the text already written below.",
                )
            subject = st.text_input(
                "Subject", result.email.subject, key=f"subj_{result.db_id or id(result)}"
            )
            body = st.text_area(
                "Body", result.email.body, height=380, key=f"body_{result.db_id or id(result)}"
            )
            st.caption(f"{len(body.split())} words")
            with st.expander("Preview with formatting"):
                st.markdown(body)

            c1, c2 = st.columns(2)
            with c1:
                if st.button("Save edits", width="stretch", key=f"save_{id(result)}"):
                    result.email.subject = subject
                    result.email.body = body
                    result.job.recruiter_email = recipient.strip()
                    result.job.recruiter_name = recruiter_name.strip()
                    if result.db_id:
                        db.update_email_body(result.db_id, subject, body)
                        db.update_recipient(
                            result.db_id, recipient.strip(), recruiter_name.strip()
                        )
                    st.success("Saved.")
            with c2:
                disabled = not gmail_service.is_connected()
                if st.button(
                    "Create Gmail draft", type="primary", width="stretch",
                    disabled=disabled, key=f"draft_{id(result)}",
                ):
                    result.email.subject = subject
                    result.email.body = body
                    result.job.recruiter_email = recipient.strip()
                    result.job.recruiter_name = recruiter_name.strip()
                    outcome = gmail_service.create_draft(
                        to=recipient.strip(), subject=subject, body=body,
                        attachment_path=resume_attachment_path(),
                    )
                    if outcome.ok:
                        result.status = "Draft Created"
                        if result.db_id:
                            db.update_email_body(result.db_id, subject, body)
                            db.update_recipient(
                                result.db_id, recipient.strip(), recruiter_name.strip()
                            )
                            db.set_gmail_draft(result.db_id, outcome.draft_id, "Created")
                        st.success("Draft created in Gmail.")
                        url = gmail_service.draft_url(outcome.draft_id)
                        if url:
                            st.markdown(f"[Open the draft in Gmail]({url})")
                    else:
                        st.error(outcome.message)
                if disabled:
                    st.caption("Connect Gmail first.")

    with tab_match:
        render_match_block(result.match)

    with tab_review:
        render_critique_block(result.critique)
        if result.revision_count:
            st.caption(f"The writer revised this email {result.revision_count} time(s).")

    with tab_job:
        analysis = result.job_analysis
        if analysis is None:
            st.info("No job analysis available.")
        else:
            st.markdown(f"**Role:** {analysis.role or '—'}  ·  **Domain:** {analysis.domain or '—'}")
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**Required skills**")
                st.write(", ".join(analysis.required_skills) or "—")
                st.markdown("**Responsibilities**")
                for r in analysis.responsibilities or ["—"]:
                    st.markdown(f"- {r}")
            with c2:
                st.markdown("**Preferred skills**")
                st.write(", ".join(analysis.preferred_skills) or "—")
                st.markdown("**Personalization hooks**")
                for p in analysis.personalization_opportunities or ["—"]:
                    st.markdown(f"- {p}")

        research = result.company_research
        if research:
            with st.expander("Company research"):
                if not research.grounded:
                    st.warning(
                        "No grounded company information was available, so the email "
                        "avoids company-specific claims."
                    )
                else:
                    st.write(research.what_they_do or "—")
                    if research.main_product:
                        st.markdown(f"**Main product:** {research.main_product}")
                    if research.recent_developments:
                        st.markdown("**Recent developments**")
                        for d in research.recent_developments:
                            st.markdown(f"- {d}")
                    if research.sources:
                        st.caption("Sources: " + ", ".join(research.sources))
