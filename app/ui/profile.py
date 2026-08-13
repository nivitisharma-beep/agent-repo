"""Profile page: one-time resume onboarding, then review/edit/save."""

from __future__ import annotations

import time
from pathlib import Path

import streamlit as st

from app.config import settings
from app.models.candidate import (
    CandidateProfile,
    Certification,
    Education,
    Experience,
    Project,
    Skills,
)
from app.services import database as db
from app.services.llm import LLMError
from app.services.profile_extractor import extract_profile
from app.services.resume_parser import ResumeParseError, extract_text
from app.ui.common import current_profile, require_llm


def render() -> None:
    st.title("Candidate Profile")

    profile = current_profile()
    if profile is None and st.session_state.get("draft_profile") is None:
        _render_onboarding()
        return

    if st.session_state.get("draft_profile") is not None:
        _render_review()
        return

    _render_saved(profile)


# ---------------------------------------------------------------------------
def _render_onboarding() -> None:
    st.markdown(
        "Upload your resume once. Everything after this — every company, every email — "
        "reuses the profile extracted here."
    )

    uploaded = st.file_uploader(
        "Resume (.pdf or .docx)", type=["pdf", "docx"], key="resume_uploader"
    )
    if uploaded is None:
        st.info("Supported formats: PDF and DOCX. Scanned/image-only PDFs will not work.")
        return

    if not require_llm():
        return

    if st.button("Extract profile", type="primary", width="stretch"):
        _process_resume(uploaded)


def _process_resume(uploaded) -> None:
    data = uploaded.getvalue()

    with st.status("Reading your resume…", expanded=True) as status:
        try:
            st.write("Extracting text…")
            text = extract_text(data, uploaded.name)
        except ResumeParseError as exc:
            status.update(label="Could not read the resume", state="error")
            st.error(str(exc))
            return
        except Exception as exc:
            status.update(label="Unexpected error", state="error")
            st.error(f"Something went wrong reading the file: {exc}")
            return

        st.write(f"Extracted {len(text):,} characters.")

        try:
            st.write("Structuring your profile with the LLM…")
            profile = extract_profile(text)
        except LLMError as exc:
            status.update(label="Profile extraction failed", state="error")
            st.error(f"The LLM could not produce a valid profile: {exc}")
            st.caption("Check your API key, model name and network, then try again.")
            return
        except Exception as exc:
            status.update(label="Profile extraction failed", state="error")
            st.error(f"Unexpected error: {exc}")
            return

        status.update(label="Profile extracted", state="complete")

    # Persist the raw file so it can be attached to Gmail drafts later.
    settings.ensure_dirs()
    safe_name = Path(uploaded.name).name
    dest = settings.resume_dir / f"{int(time.time())}_{safe_name}"
    try:
        dest.write_bytes(data)
    except OSError as exc:
        st.warning(f"Resume saved to the database but not to disk ({exc}); attachments disabled.")
        dest = None

    st.session_state.draft_profile = profile
    st.session_state.resume_text = text
    st.session_state.resume_path = str(dest) if dest else ""
    st.session_state.resume_filename = safe_name
    st.session_state.resume_mimetype = uploaded.type or ""
    st.rerun()


# ---------------------------------------------------------------------------
def _render_review() -> None:
    st.markdown("### Review what was extracted")
    st.caption(
        "Nothing here was invented — fields the parser could not find were left blank. "
        "Correct anything that is wrong, then save."
    )

    draft: CandidateProfile = st.session_state.draft_profile
    edited = _profile_form(draft, key_prefix="review")

    missing = edited.missing_core_fields()
    if missing:
        st.warning("Still empty: " + ", ".join(missing) + ". You can save anyway and fill in later.")

    c1, c2 = st.columns([1, 1])
    with c1:
        if st.button("Save profile", type="primary", width="stretch"):
            _save(edited)
    with c2:
        if st.button("Discard and start over", width="stretch"):
            st.session_state.draft_profile = None
            st.rerun()


def _save(profile: CandidateProfile) -> None:
    try:
        profile_id = db.save_profile(profile)
        if st.session_state.get("resume_filename"):
            db.save_resume(
                profile_id=profile_id,
                filename=st.session_state.get("resume_filename", ""),
                mimetype=st.session_state.get("resume_mimetype", ""),
                file_path=st.session_state.get("resume_path", ""),
                raw_text=st.session_state.get("resume_text", ""),
            )
    except Exception as exc:
        st.error(f"Could not save the profile: {exc}")
        return

    st.session_state.profile = profile
    st.session_state.profile_id = profile_id
    st.session_state.draft_profile = None
    st.success("Profile saved. You can now upload a jobs spreadsheet on the Bulk Applications page.")
    time.sleep(0.6)
    st.rerun()


# ---------------------------------------------------------------------------
def _render_saved(profile: CandidateProfile) -> None:
    top = st.columns([3, 1, 1])
    with top[0]:
        st.markdown(f"## {profile.name or '(no name)'}")
        bits = [b for b in [profile.email, profile.phone, profile.location] if b]
        if bits:
            st.caption(" · ".join(bits))
        links = [
            f"[LinkedIn]({profile.linkedin})" if profile.linkedin else "",
            f"[GitHub]({profile.github})" if profile.github else "",
            f"[Portfolio]({profile.portfolio})" if profile.portfolio else "",
        ]
        links = [l for l in links if l]
        if links:
            st.markdown(" · ".join(links))
    with top[1]:
        edit = st.button("Edit profile", width="stretch")
    with top[2]:
        replace = st.button("New resume", width="stretch")

    if replace:
        st.session_state.profile = None
        st.session_state.draft_profile = None
        st.rerun()

    if st.session_state.get("resume_filename"):
        st.caption(f"Resume on file: **{st.session_state.resume_filename}** (attached to drafts)")

    if edit:
        st.session_state.editing_profile = True

    if st.session_state.get("editing_profile"):
        st.divider()
        edited = _profile_form(profile, key_prefix="edit")
        c1, c2 = st.columns(2)
        with c1:
            if st.button("Save changes", type="primary", width="stretch"):
                db.save_profile(edited)
                st.session_state.profile = edited
                st.session_state.editing_profile = False
                st.success("Profile updated.")
                time.sleep(0.5)
                st.rerun()
        with c2:
            if st.button("Cancel", width="stretch"):
                st.session_state.editing_profile = False
                st.rerun()
        return

    _render_readonly(profile)


def _render_readonly(profile: CandidateProfile) -> None:
    st.divider()
    if profile.education:
        st.markdown("### Education")
        for e in profile.education:
            head = ", ".join([b for b in [e.degree, e.field] if b]) or "(degree not stated)"
            st.markdown(f"**{head}** — {e.institution}")
            meta = " · ".join([b for b in [f"{e.start_date} – {e.end_date}".strip(" –"), e.cgpa_or_score] if b])
            if meta:
                st.caption(meta)

    if profile.experience:
        st.markdown("### Experience")
        for x in profile.experience:
            st.markdown(f"**{x.role or '(role)'}** — {x.company or '(company)'}")
            span = f"{x.start_date} – {x.end_date}".strip(" –")
            if span:
                st.caption(span)
            if x.description:
                st.write(x.description)
            for a in x.achievements:
                st.markdown(f"- {a}")
            if x.technologies:
                st.caption("Tech: " + ", ".join(x.technologies))

    if profile.projects:
        st.markdown("### Projects")
        for p in profile.projects:
            st.markdown(f"**{p.name}**")
            if p.description:
                st.write(p.description)
            for a in p.achievements:
                st.markdown(f"- {a}")
            if p.technologies:
                st.caption("Tech: " + ", ".join(p.technologies))

    flat = profile.skills.flat()
    if flat:
        st.markdown("### Skills")
        st.write(", ".join(flat))

    if profile.achievements:
        st.markdown("### Achievements")
        for a in profile.achievements:
            st.markdown(f"- {a}")

    if profile.certifications:
        st.markdown("### Certifications")
        for c in profile.certifications:
            st.markdown(f"- {', '.join([b for b in [c.name, c.issuer, c.date] if b])}")

    if profile.positions_of_responsibility:
        st.markdown("### Positions of responsibility")
        for p in profile.positions_of_responsibility:
            st.markdown(f"- {p}")


# ---------------------------------------------------------------------------
# Editable form
# ---------------------------------------------------------------------------
def _lines_to_list(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _csv_to_list(text: str) -> list[str]:
    return [item.strip() for item in (text or "").split(",") if item.strip()]


def _profile_form(profile: CandidateProfile, key_prefix: str) -> CandidateProfile:
    """Render editable widgets and return a new CandidateProfile."""
    k = lambda name: f"{key_prefix}_{name}"  # noqa: E731

    st.markdown("#### Contact")
    c1, c2 = st.columns(2)
    with c1:
        name = st.text_input("Name", profile.name, key=k("name"))
        email = st.text_input("Email", profile.email, key=k("email"))
        phone = st.text_input("Phone", profile.phone, key=k("phone"))
        location = st.text_input("Location", profile.location, key=k("loc"))
    with c2:
        linkedin = st.text_input("LinkedIn", profile.linkedin, key=k("li"))
        github = st.text_input("GitHub", profile.github, key=k("gh"))
        portfolio = st.text_input("Portfolio", profile.portfolio, key=k("pf"))

    with st.expander(f"Education ({len(profile.education)})", expanded=False):
        education = []
        count = st.number_input(
            "Number of entries", 0, 15, len(profile.education), key=k("edu_n")
        )
        for i in range(int(count)):
            src = profile.education[i] if i < len(profile.education) else Education()
            st.markdown(f"**Entry {i + 1}**")
            a, b = st.columns(2)
            with a:
                inst = st.text_input("Institution", src.institution, key=k(f"edu_i_{i}"))
                degree = st.text_input("Degree", src.degree, key=k(f"edu_d_{i}"))
                fld = st.text_input("Field", src.field, key=k(f"edu_f_{i}"))
            with b:
                sd = st.text_input("Start", src.start_date, key=k(f"edu_s_{i}"))
                ed = st.text_input("End", src.end_date, key=k(f"edu_e_{i}"))
                score = st.text_input("CGPA / score", src.cgpa_or_score, key=k(f"edu_g_{i}"))
            education.append(
                Education(
                    institution=inst, degree=degree, field=fld,
                    start_date=sd, end_date=ed, cgpa_or_score=score,
                )
            )

    with st.expander(f"Experience ({len(profile.experience)})", expanded=False):
        experience = []
        count = st.number_input(
            "Number of entries", 0, 20, len(profile.experience), key=k("exp_n")
        )
        for i in range(int(count)):
            src = profile.experience[i] if i < len(profile.experience) else Experience()
            st.markdown(f"**Entry {i + 1}**")
            a, b = st.columns(2)
            with a:
                company = st.text_input("Company", src.company, key=k(f"exp_c_{i}"))
                role = st.text_input("Role", src.role, key=k(f"exp_r_{i}"))
            with b:
                sd = st.text_input("Start", src.start_date, key=k(f"exp_s_{i}"))
                ed = st.text_input("End", src.end_date, key=k(f"exp_e_{i}"))
            desc = st.text_area("Description", src.description, key=k(f"exp_d_{i}"), height=80)
            tech = st.text_input(
                "Technologies (comma-separated)", ", ".join(src.technologies), key=k(f"exp_t_{i}")
            )
            ach = st.text_area(
                "Achievements (one per line)", "\n".join(src.achievements),
                key=k(f"exp_a_{i}"), height=90,
            )
            experience.append(
                Experience(
                    company=company, role=role, start_date=sd, end_date=ed,
                    description=desc, technologies=_csv_to_list(tech),
                    achievements=_lines_to_list(ach),
                )
            )

    with st.expander(f"Projects ({len(profile.projects)})", expanded=False):
        projects = []
        count = st.number_input("Number of entries", 0, 25, len(profile.projects), key=k("prj_n"))
        for i in range(int(count)):
            src = profile.projects[i] if i < len(profile.projects) else Project()
            st.markdown(f"**Entry {i + 1}**")
            pname = st.text_input("Name", src.name, key=k(f"prj_n_{i}"))
            desc = st.text_area("Description", src.description, key=k(f"prj_d_{i}"), height=80)
            tech = st.text_input(
                "Technologies (comma-separated)", ", ".join(src.technologies), key=k(f"prj_t_{i}")
            )
            ach = st.text_area(
                "Achievements (one per line)", "\n".join(src.achievements),
                key=k(f"prj_a_{i}"), height=80,
            )
            links = st.text_input(
                "Links (comma-separated)", ", ".join(src.links), key=k(f"prj_l_{i}")
            )
            projects.append(
                Project(
                    name=pname, description=desc, technologies=_csv_to_list(tech),
                    achievements=_lines_to_list(ach), links=_csv_to_list(links),
                )
            )

    with st.expander("Skills", expanded=False):
        s = profile.skills
        a, b = st.columns(2)
        with a:
            langs = st.text_input("Programming languages", ", ".join(s.programming_languages), key=k("sk1"))
            frameworks = st.text_input("Frameworks", ", ".join(s.frameworks), key=k("sk2"))
            libs = st.text_input("Libraries", ", ".join(s.libraries), key=k("sk3"))
            dbs = st.text_input("Databases", ", ".join(s.databases), key=k("sk4"))
        with b:
            aiml = st.text_input("AI / ML", ", ".join(s.ai_ml), key=k("sk5"))
            tools = st.text_input("Tools", ", ".join(s.tools), key=k("sk6"))
            other = st.text_input("Other", ", ".join(s.other), key=k("sk7"))
        skills = Skills(
            programming_languages=_csv_to_list(langs),
            frameworks=_csv_to_list(frameworks),
            libraries=_csv_to_list(libs),
            databases=_csv_to_list(dbs),
            ai_ml=_csv_to_list(aiml),
            tools=_csv_to_list(tools),
            other=_csv_to_list(other),
        )

    with st.expander("Achievements, certifications and activities", expanded=False):
        achievements = _lines_to_list(
            st.text_area(
                "Achievements (one per line)", "\n".join(profile.achievements),
                key=k("ach"), height=110,
            )
        )
        cert_text = st.text_area(
            "Certifications (one per line, format: Name | Issuer | Date)",
            "\n".join(
                " | ".join([b for b in [c.name, c.issuer, c.date] if b])
                for c in profile.certifications
            ),
            key=k("cert"),
            height=90,
        )
        certifications = []
        for line in _lines_to_list(cert_text):
            parts = [p.strip() for p in line.split("|")]
            certifications.append(
                Certification(
                    name=parts[0] if parts else "",
                    issuer=parts[1] if len(parts) > 1 else "",
                    date=parts[2] if len(parts) > 2 else "",
                )
            )
        por = _lines_to_list(
            st.text_area(
                "Positions of responsibility (one per line)",
                "\n".join(profile.positions_of_responsibility), key=k("por"), height=90,
            )
        )
        extras = _lines_to_list(
            st.text_area(
                "Extracurriculars (one per line)",
                "\n".join(profile.extracurriculars), key=k("extra"), height=90,
            )
        )

    with st.expander("Preferences", expanded=False):
        roles = _csv_to_list(
            st.text_input("Preferred roles (comma-separated)", ", ".join(profile.preferred_roles), key=k("pr"))
        )
        locs = _csv_to_list(
            st.text_input(
                "Preferred locations (comma-separated)", ", ".join(profile.preferred_locations), key=k("pl")
            )
        )

    return CandidateProfile(
        name=name, email=email, phone=phone, location=location,
        linkedin=linkedin, github=github, portfolio=portfolio,
        education=education, experience=experience, projects=projects, skills=skills,
        achievements=achievements, certifications=certifications,
        extracurriculars=extras, positions_of_responsibility=por,
        preferred_roles=roles, preferred_locations=locs,
    )
