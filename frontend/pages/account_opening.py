"""Streamlit UI for the VaaniShield Agentic Account Opening workflow."""

from __future__ import annotations

import html

from frontend.api_client import APIError
from frontend.components.fintech_ui import render_stepper_html
from frontend.navigation import (
    get_previous_navigation,
    navigate_back,
    request_navigation,
)
from frontend.session_state import sign_out


ACCOUNT_SUBFEATURES = (
    "Open New Account",
    "KYC Documents",
    "Review & Submit",
    "Track Applications",
)

ACCOUNT_TYPE_OPTIONS = (
    ("SAVINGS", "Savings Account (Synthetic Demo)"),
    ("SALARY", "Salary Account (Synthetic Demo)"),
    ("CURRENT", "Current Account (Synthetic Demo)"),
)

EMPLOYMENT_OPTIONS = (
    ("SALARIED", "Salaried"),
    ("GOVERNMENT_EMPLOYEE", "Government Employee"),
    ("SELF_EMPLOYED", "Self-Employed"),
    ("BUSINESS_OWNER", "Business Owner"),
    ("STUDENT", "Student"),
    ("RETIRED", "Retired"),
    ("OTHER", "Other"),
)

NOMINEE_RELATIONSHIP_OPTIONS = (
    ("", "None"),
    ("SPOUSE", "Spouse"),
    ("PARENT", "Parent"),
    ("CHILD", "Child"),
    ("SIBLING", "Sibling"),
    ("OTHER", "Other"),
)


def _status_pill_html(status: str) -> str:
    safe_status = html.escape(str(status or "DRAFT"))
    css_key = safe_status.lower()
    return f"<span class='acct-status-pill status-{css_key}'>{safe_status}</span>"


def _synthetic_demo_pdf_bytes(doc_type: str, ref: str, fields=None) -> tuple[bytes, str]:
    if doc_type == "PHOTOGRAPH_DEMO":
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (160, 160), color=(232, 238, 247)).save(buf, format="PNG")
        return buf.getvalue(), "image/png"
    from services.kyc_document_validation import synthetic_pdf
    return synthetic_pdf(doc_type, fields or {}), "application/pdf"


def _render_requirements_checklist(st, requirements: dict):
    items = (requirements or {}).get("items") or []
    if not items:
        return
    with st.container(border=True):
        st.markdown("#### Onboarding Requirements Checklist (Policy-Driven)")
        st.caption(
            (requirements or {}).get("synthetic_disclaimer")
            or "Requirements distinguish RBI KYC baseline rules, product policies, and bank demo policies."
        )
        layer_labels = {
            "REGULATORY_BASELINE": "Regulatory Baseline",
            "PRODUCT_POLICY": "Product Policy",
            "BANK_DEMO_POLICY": "Bank / Demo Policy",
        }
        for item in items:
            c1, c2 = st.columns([2.5, 1.5])
            c1.markdown(f"**{item.get('label', item.get('requirement_key'))}**")
            c1.caption(f"{layer_labels.get(item.get('layer'), item.get('layer', ''))} · {item.get('explanation', '')}")
            c2.caption(f"Policy: {str(item.get('applicability', '')).replace('_', ' ').title()}")
            c2.write(str(item.get("status", "")).replace("_", " ").title())
            if item.get("verification_state"):
                c2.caption(str(item.get("verification_state")).replace("_", " ").title())


def _handle_api_error(st, state, exc: APIError):
    if exc.status_code == 401:
        sign_out(state)
        st.warning("Your demo session expired. Sign in again to continue.")
        st.rerun()
    payload = exc.payload if isinstance(exc.payload, dict) else {}
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, dict):
        st.error(detail.get("message") or str(exc))
        for item in detail.get("errors") or []:
            if isinstance(item, dict) and item.get("message"):
                field = item.get("field", "field")
                st.caption(f"• **{field}**: {item['message']}")
    else:
        st.error(str(exc) or "The account application request could not be completed.")


def _navigate_to(st, state, subfeature: str, *, step=None):
    state["account_application_step"] = step
    request_navigation(state, "Account Opening Assistant", subfeature, step=step)
    st.rerun()


def _render_readiness(st, state, current_app):
    validation = current_app.get("validation") or {}
    requirements = current_app.get("requirements") or validation.get("requirements") or {}
    readiness = requirements.get("readiness")
    if readiness is None:
        from services.onboarding_policy import summarize_onboarding_readiness
        readiness = summarize_onboarding_readiness(requirements, validation.get("errors"))
    with st.container(border=True, key="application-readiness"):
        st.markdown("### Application readiness")
        st.write(f"Required items: **{readiness['required_completed']} of {readiness['required_total']} completed** · **{readiness['percent']}%**")
        st.caption("Required items include checks on supplied optional details. Final confirmation is a separate step.")
        for issue in readiness["blockers"]:
            st.markdown(f"**{issue['label']}**")
            st.warning(issue["message"])
            section = issue["section"]
            target = "KYC Documents" if section in {"kyc_ovd", "address_proof", "photograph"} or issue.get("document_type") else "Open New Account"
            if st.button(f"Complete {issue['label']}", key=f"review-requirement-{issue['requirement_key']}"):
                _navigate_to(st, state, target, step=issue.get("document_type") or section)
        if validation.get("is_valid"):
            st.success("Your application draft is ready. Review your details before submission.")
        with st.expander("Completed, optional and policy details"):
            for key, title in (("required", "Required"), ("optional", "Optional"), ("recommended", "Recommended"),
                               ("not_applicable", "Not applicable"), ("awaiting_confirmation", "Confirmation stage")):
                if not readiness[key]:
                    continue
                st.markdown(f"**{title}**")
                for item in readiness[key]:
                    status = str(item.get("status") or ("Complete" if item.get("complete") else "Needs attention")).replace("_", " ").title()
                    st.write(f"{item['label']} — {status}")
                    verification = item.get("verification_state")
                    if verification:
                        st.caption(str(verification).replace("_", " ").title())
                    if item.get("explanation"):
                        st.caption(item["explanation"])


def _render_focused_details(st, api, state, current_app):
    """Open the actual blocking section first, saving through the existing API."""
    section = state.get("account_application_step")
    ref = current_app["application_ref"]
    fields = current_app.get("fields") or {}
    definitions = {
        "personal_details": ("Personal and residential details", (
            "account_type", "date_of_birth", "phone", "employment_category", "address_line", "city", "state", "postal_code")),
        "nominee": ("Nominee details (optional)", ("nominee_name", "nominee_relationship")),
        "consent": ("KYC consent and accuracy declaration", ("consent_accepted",)),
        "initial_deposit": ("Funding declaration", ("initial_deposit_amount",)),
        "tax_declaration": ("Form 60 declaration", ("father_or_spouse_name", "declaration_reason", "agricultural_income_inr", "other_income_inr")),
        "product_specific": ("Employment and business details", (
            ("employer_name", "employment_status") if current_app.get("account_type") == "SALARY"
            else ("business_name", "business_type", "business_address", "nature_of_business"))),
    }
    if section == "mobile_verification":
        _render_mobile_verification(st, api, state, ref, fields)
    elif section in definitions:
        title, names = definitions[section]
        st.markdown(f"### Complete {title}")
        if section == "nominee":
            st.info("You entered a nominee name. Please provide the nominee's relationship, or remove the nominee name if you do not wish to register a nominee.")
        source = (fields.get("form60_data") or {}) if section == "tax_declaration" else {**fields, "account_type": current_app.get("account_type")}
        choices = {
            "account_type": ACCOUNT_TYPE_OPTIONS,
            "nominee_relationship": NOMINEE_RELATIONSHIP_OPTIONS,
            "employment_category": EMPLOYMENT_OPTIONS,
            "employment_status": tuple((v, v.replace("_", " ").title()) for v in ("", "PERMANENT", "CONTRACT", "PROBATION", "GOVERNMENT", "OTHER")),
            "business_type": tuple((v, v.replace("_", " ").title()) for v in ("", "SOLE_PROPRIETORSHIP", "PARTNERSHIP", "LLP", "PRIVATE_LIMITED", "FREELANCER_PROFESSIONAL", "OTHER")),
        }
        changes = {}
        with st.form(f"focused-details-{ref}-{section}"):
            for name in names:
                label = name.replace("_", " ").title()
                key = f"focused-{ref}-{name}"
                if name == "consent_accepted":
                    changes[name] = st.checkbox("I accept the KYC terms and synthetic demo status, and confirm that my information is accurate.", value=bool(source.get(name)), key=key)
                elif name in choices:
                    codes = [code for code, _ in choices[name]]
                    labels = dict(choices[name])
                    value = source.get(name) or ""
                    changes[name] = st.selectbox(label, codes, index=codes.index(value) if value in codes else 0,
                                                  format_func=lambda code, labels=labels: labels.get(code) or "None", key=key) or None
                else:
                    changes[name] = st.text_input(label, value=str(source.get(name) or ""), key=key).strip() or None
            save = st.form_submit_button("Save and return to review", type="primary")
        if save:
            try:
                if section == "tax_declaration":
                    changes = {"form60_data": changes}
                updated = api.update_account_application(ref, changes)
                state["account_application_cache"] = updated
                state["account_application_review_digest"] = None
                _navigate_to(st, state, "Review & Submit")
            except APIError as exc:
                _handle_api_error(st, state, exc)
    else:
        return False
    if st.button("Edit full application", key="focused-edit-all"):
        _navigate_to(st, state, "Open New Account")
    if st.button("Back to review", key="focused-back-review"):
        _navigate_to(st, state, "Review & Submit")
    return True


def _render_step_header(st, state, current_subfeature: str, current_app: dict | None):
    st.markdown(
        "<div class='section-eyebrow'>ACCOUNT SERVICES · SYNTHETIC DEMO ONBOARDING</div>",
        unsafe_allow_html=True,
    )
    prev_feature, prev_subfeature = get_previous_navigation(state)
    back_label = f"← Back to {prev_feature}" if prev_feature != "Account Opening Assistant" else f"← Back to {prev_subfeature}"

    top_back, top_left, top_right = st.columns([1.1, 2.3, 1.0])
    with top_back:
        if st.button(
            back_label,
            key="account-opening-back-btn",
            help="Return to previous section without losing application progress or draft data",
            width="stretch",
        ):
            navigate_back(state)
            st.rerun()
    with top_left:
        st.caption(
            "Synthetic demonstration account opening only. Eligibility rules, KYC uploads, "
            "and submission statuses are simulated and never open a real bank account."
        )
    with top_right:
        is_open = bool(state.get("assistant_open"))
        if st.button(
            "✕ Close Vaani AI" if is_open else "✨ Ask Vaani AI",
            key="account-open-vaani-btn",
            width="stretch",
        ):
            state["assistant_open"] = not is_open
            st.rerun()

    step_idx = ACCOUNT_SUBFEATURES.index(current_subfeature) if current_subfeature in ACCOUNT_SUBFEATURES else 0
    st.markdown(render_stepper_html(list(ACCOUNT_SUBFEATURES), step_idx), unsafe_allow_html=True)

    nav_cols = st.columns(len(ACCOUNT_SUBFEATURES))
    for idx, label in enumerate(ACCOUNT_SUBFEATURES):
        is_current = label == current_subfeature
        button_label = f"● {label}" if is_current else label
        if nav_cols[idx].button(
            button_label,
            key=f"account-step-nav-{idx}",
            type="primary" if is_current else "secondary",
            width="stretch",
        ):
            if not is_current:
                _navigate_to(st, state, label)

    if current_app:
        progress = current_app.get("progress") or {}
        pct = int(progress.get("percent") or 0)
        status = current_app.get("status", "DRAFT")
        type_label = current_app.get("account_type_label") or "Account type not selected"
        ref = current_app.get("application_ref", "—")
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([1.45, 1.45, 1.25, 1.05])
            c1.markdown(f"**Application Ref**\n\n`{ref}`")
            c2.markdown(f"**Account Type**\n\n{type_label}")
            c3.markdown(
                f"**Workflow Status**\n\n{_status_pill_html(status)}",
                unsafe_allow_html=True,
            )
            c4.markdown(f"**Completion**\n\n**{pct}%**")
            st.progress(min(max(pct / 100.0, 0.0), 1.0))


def _render_validation_checklist(st, validation: dict):
    missing_fields = validation.get("missing_fields") or []
    missing_docs = validation.get("missing_documents") or []
    errors = validation.get("errors") or []
    ready = bool(validation.get("is_valid"))
    with st.container(border=True):
        st.markdown("#### Deterministic Validation Checklist")
        if ready:
            st.success("All required fields, eligibility rules, and synthetic KYC documents are complete.")
            return
        if missing_fields:
            st.warning("Missing required fields: " + ", ".join(missing_fields))
        if missing_docs:
            st.warning("Required document checks need attention: " + ", ".join(missing_docs))
        for err in errors:
            if isinstance(err, dict) and err.get("message"):
                st.caption(f"• **{err.get('field', 'field')}**: {err['message']}")


def _render_review_section(st, title, items):
    with st.expander(title):
        st.markdown(f"#### {title}")
        for label, value in items:
            label_col, value_col = st.columns([1, 2.2])
            label_col.caption(label)
            value_col.write(str(value) if value else "Not provided")


def _render_document_checklist(st, documents):
    with st.container(border=True):
        st.markdown("#### Document checklist")
        for doc in documents:
            if not doc.get("required") and not doc.get("uploaded"):
                continue
            label, status = st.columns([1.6, 2])
            label.markdown(f"**{doc.get('label', doc['document_type'])}**")
            status.write(str(doc.get("validation_status") or ("Uploaded" if doc.get("uploaded") else "Missing")).replace("_", " ").title())
            status.caption(doc.get("validation_message") or "Uploaded documents are not identity verification.")


def _render_open_new_account(st, api, state, current_app: dict | None, options_data: dict):
    options = options_data.get("account_types") or []
    if options:
        cols = st.columns(len(options))
        for idx, opt in enumerate(options):
            with cols[idx]:
                with st.container(border=True):
                    st.markdown(f"#### {opt.get('label', opt.get('account_type'))}")
                    st.write(opt.get("description", ""))
                    docs = ", ".join(
                        d.get("label", d.get("document_type", ""))
                        for d in (opt.get("required_documents") or [])
                    )
                    st.caption(f"Required demo KYC: {docs}")
                    st.caption(opt.get("employment_rule", ""))

    if current_app is None:
        with st.container(border=True):
            st.markdown("#### Start a Synthetic Account Application")
            st.write(
                "Select an account type below or ask Vaani AI: "
                "*\"Vani, I want to open another savings account. Can you help me complete the process?\"*"
            )
            type_labels = {code: label for code, label in ACCOUNT_TYPE_OPTIONS}
            chosen_type = st.selectbox(
                "Account type",
                [code for code, _ in ACCOUNT_TYPE_OPTIONS],
                format_func=lambda code: type_labels.get(code, code),
                key="account-start-type-select",
            )
            if st.button("Start Application Draft", key="account-start-btn", type="primary"):
                try:
                    created = api.start_account_application(chosen_type)
                    state["account_application_cache"] = created
                    st.success(f"Draft application `{created['application_ref']}` started.")
                    st.rerun()
                except APIError as exc:
                    _handle_api_error(st, state, exc)
        return

    if _render_focused_details(st, api, state, current_app):
        return

    ref = current_app["application_ref"]
    fields = current_app.get("fields") or {}
    current_type = current_app.get("account_type") or "SAVINGS"

    with st.container(border=True):
        st.markdown("#### Authenticated Applicant Profile (Pre-filled from Demo Identity)")
        p1, p2, p3 = st.columns(3)
        p1.text_input("Full Name (Authenticated)", value=fields.get("full_name") or "", disabled=True)
        p2.text_input("Email Address", value=fields.get("email") or "", disabled=True)
        p3.text_input("Profile Reference", value=ref, disabled=True)

    with st.container(border=True):
        form_hdr_left, form_hdr_right = st.columns([3, 1.35])
        with form_hdr_left:
            st.markdown("#### Application Details Form")
            st.caption("Your progress is saved as a draft so you can resume at any time.")
        with form_hdr_right:
            if st.button(
                "Fill Demo Applicant Details",
                key="account-fill-demo-btn",
                width="stretch",
                help="Populate synthetic demo applicant details for quick demonstration",
            ):
                demo_changes = {
                    "account_type": current_type or "SAVINGS",
                    "date_of_birth": fields.get("date_of_birth") or "1996-05-14",
                    "phone": fields.get("phone") or "9876543210",
                    "employment_category": fields.get("employment_category") or "SALARIED",
                    "address_line": fields.get("address_line") or "42 MG Road, Indiranagar",
                    "city": fields.get("city") or "Bengaluru",
                    "state": fields.get("state") or "Karnataka",
                    "postal_code": fields.get("postal_code") or "560038",
                }
                if not fields.get("nominee_name") and not fields.get("nominee_relationship"):
                    demo_changes.update(nominee_name="Meera Sharma", nominee_relationship="SPOUSE")
                try:
                    updated = api.update_account_application(ref, demo_changes)
                    state["account_application_cache"] = updated
                    st.success("Synthetic demo applicant details saved to draft.")
                    st.rerun()
                except APIError as exc:
                    _handle_api_error(st, state, exc)

        type_codes = [code for code, _ in ACCOUNT_TYPE_OPTIONS]
        type_labels = {code: label for code, label in ACCOUNT_TYPE_OPTIONS}
        type_index = type_codes.index(current_type) if current_type in type_codes else 0

        emp_codes = [code for code, _ in EMPLOYMENT_OPTIONS]
        emp_labels = {code: label for code, label in EMPLOYMENT_OPTIONS}
        current_emp = fields.get("employment_category")
        emp_index = emp_codes.index(current_emp) if current_emp in emp_codes else 0

        rel_codes = [code for code, _ in NOMINEE_RELATIONSHIP_OPTIONS]
        rel_labels = {code: label for code, label in NOMINEE_RELATIONSHIP_OPTIONS}
        current_rel = fields.get("nominee_relationship") or ""
        rel_index = rel_codes.index(current_rel) if current_rel in rel_codes else 0

        with st.form("account_application_details_form"):
            selected_type = st.selectbox(
                "Account Type",
                type_codes,
                index=type_index,
                format_func=lambda code: type_labels.get(code, code),
            )
            f1, f2, f3 = st.columns(3)
            with f1:
                dob = st.text_input(
                    "Date of Birth (YYYY-MM-DD)",
                    value=fields.get("date_of_birth") or "",
                    placeholder="1996-05-14",
                )
            with f2:
                phone = st.text_input(
                    "Indian Mobile Number (10 digits)",
                    value=fields.get("phone") or "",
                    placeholder="9876543210",
                )
            with f3:
                employment = st.selectbox(
                    "Employment Category",
                    emp_codes,
                    index=emp_index,
                    format_func=lambda code: emp_labels.get(code, code),
                )

            address_line = st.text_input(
                "Residential Address Line",
                value=fields.get("address_line") or "",
                placeholder="42 MG Road, Indiranagar",
            )
            c1, c2, c3 = st.columns(3)
            with c1:
                city = st.text_input("City", value=fields.get("city") or "", placeholder="Bengaluru")
            with c2:
                state_name = st.text_input("State", value=fields.get("state") or "", placeholder="Karnataka")
            with c3:
                postal_code = st.text_input(
                    "6-Digit PIN Code",
                    value=fields.get("postal_code") or "",
                    placeholder="560038",
                )

            n1, n2 = st.columns(2)
            with n1:
                nominee_name = st.text_input(
                    "Nominee Name (Optional)",
                    value=fields.get("nominee_name") or "",
                    placeholder="Meera Sharma",
                )
            with n2:
                nominee_relationship = st.selectbox(
                    "Nominee Relationship (Optional)",
                    rel_codes,
                    index=rel_index,
                    format_func=lambda code: rel_labels.get(code, code),
                )

            save_col, next_col = st.columns(2)
            save_clicked = save_col.form_submit_button("Save Draft Progress", type="primary", width="stretch")
            save_and_kyc = next_col.form_submit_button("Save & Continue to KYC Documents →", width="stretch")

        if save_clicked or save_and_kyc:
            changes = {
                "account_type": selected_type,
                "employment_category": employment,
            }
            if dob.strip():
                changes["date_of_birth"] = dob.strip()
            if phone.strip():
                changes["phone"] = phone.strip()
            if address_line.strip():
                changes["address_line"] = address_line.strip()
            if city.strip():
                changes["city"] = city.strip()
            if state_name.strip():
                changes["state"] = state_name.strip()
            if postal_code.strip():
                changes["postal_code"] = postal_code.strip()
            if nominee_name.strip():
                changes["nominee_name"] = nominee_name.strip()
            elif fields.get("nominee_name"):
                changes["nominee_name"] = None
            if nominee_relationship:
                changes["nominee_relationship"] = nominee_relationship
            elif fields.get("nominee_relationship"):
                changes["nominee_relationship"] = None

            try:
                updated = api.update_account_application(ref, changes)
                state["account_application_cache"] = updated
                st.success("Application draft saved.")
                if save_and_kyc:
                    _navigate_to(st, state, "KYC Documents")
                else:
                    st.rerun()
            except APIError as exc:
                _handle_api_error(st, state, exc)

    # Extended Configurable Onboarding Sections: OVD / PAN vs Form 60 / OTP / Product / Deposit
    ovd_options = options_data.get("ovd_options") or []
    ovd_codes = [opt["code"] for opt in ovd_options] or [
        "AADHAAR_DEMO", "PASSPORT_DEMO", "DRIVING_LICENCE_DEMO",
        "VOTER_ID_DEMO", "NREGA_JOB_CARD_DEMO", "NPR_LETTER_DEMO",
    ]
    ovd_labels = {opt["code"]: opt["label"] for opt in ovd_options}
    cur_ovd = fields.get("selected_ovd_type") or "AADHAAR_DEMO"
    if cur_ovd not in ovd_codes:
        cur_ovd = ovd_codes[0]

    with st.container(border=True):
        st.markdown("#### KYC Alternatives, Tax Declaration & Mobile Verification")
        st.caption(
            "RBI baseline options: choose any Officially Valid Document (Aadhaar is optional) "
            "and PAN or Form 60 declaration."
        )
        k1, k2 = st.columns(2)
        chosen_ovd = k1.selectbox(
            "Preferred Officially Valid Document (OVD)",
            ovd_codes,
            index=ovd_codes.index(cur_ovd),
            format_func=lambda code: ovd_labels.get(code, code),
            key=f"ovd-choice-{ref}",
        )
        ovd_addr_flag = k2.checkbox(
            "Chosen OVD carries my current residential address",
            value=bool(fields.get("ovd_has_current_address", True)),
            key=f"ovd-has-addr-{ref}",
        )
        tax_modes = ("PAN", "FORM_60")
        cur_tax = fields.get("tax_declaration_type") or "PAN"
        tax_idx = tax_modes.index(cur_tax) if cur_tax in tax_modes else 0
        chosen_tax = st.selectbox(
            "Tax Declaration Mode",
            list(tax_modes),
            index=tax_idx,
            format_func=lambda m: "PAN (Permanent Account Number)" if m == "PAN" else "Form 60 Declaration (No PAN)",
            key=f"tax-mode-{ref}",
        )
        f60 = fields.get("form60_data") or {}
        f60_father = f60_reason = f60_ag = f60_other = ""
        if chosen_tax == "FORM_60":
            fc1, fc2 = st.columns(2)
            f60_father = fc1.text_input(
                "Father / Spouse Full Name (Form 60)",
                value=f60.get("father_or_spouse_name") or "",
                key=f"form60-father-{ref}",
            )
            f60_reason = fc2.text_input(
                "Reason for Not Holding PAN (Form 60)",
                value=f60.get("declaration_reason") or "",
                placeholder="Applicant does not hold PAN under Rule 114B",
                key=f"form60-reason-{ref}",
            )
            fc3, fc4 = st.columns(2)
            f60_ag = fc3.text_input(
                "Agricultural Income (INR, Optional)",
                value=str(f60.get("agricultural_income_inr") or "0.00"),
                key=f"form60-ag-{ref}",
            )
            f60_other = fc4.text_input(
                "Other Annual Income (INR, Optional)",
                value=str(f60.get("other_income_inr") or "0.00"),
                key=f"form60-other-{ref}",
            )

        # Product-specific & Initial Funding Declaration
        emp_name_val = emp_stat_val = emp_id_val = emp_inc_val = ""
        biz_name_val = biz_type_val = biz_addr_val = biz_nature_val = biz_reg_val = biz_turn_val = ""
        if current_type == "SALARY":
            st.markdown("##### Salary Account Employer Details")
            sc1, sc2 = st.columns(2)
            emp_name_val = sc1.text_input("Employer Name", value=fields.get("employer_name") or "", key=f"emp-name-{ref}")
            emp_stat_opts = ("", "PERMANENT", "PROBATION", "CONTRACT", "GOVERNMENT", "OTHER")
            cur_es = fields.get("employment_status") or ""
            emp_stat_val = sc2.selectbox(
                "Employment Status",
                list(emp_stat_opts),
                index=emp_stat_opts.index(cur_es) if cur_es in emp_stat_opts else 0,
                key=f"emp-status-{ref}",
            )
            sc3, sc4 = st.columns(2)
            emp_id_val = sc3.text_input("Employee ID (Optional)", value=fields.get("employee_identifier") or "", key=f"emp-id-{ref}")
            emp_inc_val = sc4.text_input("Declared Monthly Income (INR)", value=str(fields.get("declared_monthly_income") or ""), key=f"emp-inc-{ref}")
        elif current_type == "CURRENT":
            st.markdown("##### Current Account Business Profile")
            bc1, bc2 = st.columns(2)
            biz_name_val = bc1.text_input("Business / Entity Name", value=fields.get("business_name") or "", key=f"biz-name-{ref}")
            biz_type_opts = ("", "SOLE_PROPRIETORSHIP", "PARTNERSHIP", "LLP", "PRIVATE_LIMITED", "FREELANCER_PROFESSIONAL", "OTHER")
            cur_bt = fields.get("business_type") or ""
            biz_type_val = bc2.selectbox(
                "Business Constitution",
                list(biz_type_opts),
                index=biz_type_opts.index(cur_bt) if cur_bt in biz_type_opts else 0,
                key=f"biz-type-{ref}",
            )
            biz_addr_val = st.text_input("Business Address", value=fields.get("business_address") or "", key=f"biz-addr-{ref}")
            bc3, bc4, bc5 = st.columns(3)
            biz_nature_val = bc3.text_input("Nature of Business", value=fields.get("nature_of_business") or "", key=f"biz-nature-{ref}")
            reg_opts = ("", "GST", "UDYAM_MSME", "SHOP_AND_ESTABLISHMENT", "INCORPORATION_CERT", "PROFESSIONAL_PRACTICE", "OTHER")
            cur_br = fields.get("business_registration_type") or ""
            biz_reg_val = bc4.selectbox(
                "Registration Type",
                list(reg_opts),
                index=reg_opts.index(cur_br) if cur_br in reg_opts else 0,
                key=f"biz-reg-{ref}",
            )
            turn_opts = ("", "UP_TO_10L", "10L_TO_50L", "50L_TO_2CR", "ABOVE_2CR")
            cur_tb = fields.get("annual_turnover_band") or ""
            biz_turn_val = bc5.selectbox(
                "Annual Turnover Band",
                list(turn_opts),
                index=turn_opts.index(cur_tb) if cur_tb in turn_opts else 0,
                key=f"biz-turn-{ref}",
            )

        min_dep = ((options_data.get("bank_demo_policy") or {}).get("min_initial_deposit") or {}).get(current_type, "0.00")
        dep_val = st.text_input(
            f"Initial Funding Declaration (INR · Policy minimum: INR {min_dep}; declaration only, no real payment executed)",
            value=str(fields.get("initial_deposit_amount") or "0.00"),
            key=f"initial-deposit-{ref}",
        )

        if st.button("Save Onboarding Policy & Product Options", key=f"save-onboarding-opts-{ref}", type="primary"):
            opt_changes = {
                "selected_ovd_type": chosen_ovd,
                "ovd_has_current_address": ovd_addr_flag,
                "tax_declaration_type": chosen_tax,
                "initial_deposit_amount": dep_val.strip() or "0.00",
            }
            if chosen_tax == "FORM_60":
                f60_payload = {}
                if f60_father.strip():
                    f60_payload["father_or_spouse_name"] = f60_father.strip()
                if f60_reason.strip():
                    f60_payload["declaration_reason"] = f60_reason.strip()
                if f60_ag.strip():
                    f60_payload["agricultural_income_inr"] = f60_ag.strip()
                if f60_other.strip():
                    f60_payload["other_income_inr"] = f60_other.strip()
                if f60_payload:
                    opt_changes["form60_data"] = f60_payload
            if current_type == "SALARY":
                if emp_name_val.strip():
                    opt_changes["employer_name"] = emp_name_val.strip()
                if emp_stat_val:
                    opt_changes["employment_status"] = emp_stat_val
                if emp_id_val.strip():
                    opt_changes["employee_identifier"] = emp_id_val.strip()
                if emp_inc_val.strip():
                    opt_changes["declared_monthly_income"] = emp_inc_val.strip()
            elif current_type == "CURRENT":
                if biz_name_val.strip():
                    opt_changes["business_name"] = biz_name_val.strip()
                if biz_type_val:
                    opt_changes["business_type"] = biz_type_val
                if biz_addr_val.strip():
                    opt_changes["business_address"] = biz_addr_val.strip()
                if biz_nature_val.strip():
                    opt_changes["nature_of_business"] = biz_nature_val.strip()
                if biz_reg_val:
                    opt_changes["business_registration_type"] = biz_reg_val
                if biz_turn_val:
                    opt_changes["annual_turnover_band"] = biz_turn_val
            try:
                updated = api.update_account_application(ref, opt_changes)
                state["account_application_cache"] = updated
                st.success("Onboarding options saved to draft.")
                st.rerun()
            except APIError as exc:
                _handle_api_error(st, state, exc)

        _render_mobile_verification(st, api, state, ref, fields)

    _render_requirements_checklist(st, current_app.get("requirements") or {})
    _render_validation_checklist(st, current_app.get("validation") or {})


def _render_mobile_verification(st, api, state, ref, fields):
    # Synthetic Demo Mobile OTP Verification
    st.divider()
    st.markdown("##### Mobile Verification (Synthetic Demo Mode — No Real SMS Sent)")
    if fields.get("mobile_verified"):
        st.success(f"Mobile number verified via Synthetic Demo OTP at {fields.get('mobile_verified_at')}.")
    else:
        otp_c1, otp_c2, otp_c3 = st.columns([1.2, 1.2, 1.2])
        if otp_c1.button("Request Synthetic Demo OTP", key=f"otp-request-btn-{ref}"):
            try:
                otp_resp = api.request_account_application_mobile_otp(ref)
                state["account_application_dev_otp"] = otp_resp
                st.info(otp_resp.get("delivery_notice", "Synthetic demo OTP generated."))
            except APIError as exc:
                _handle_api_error(st, state, exc)
        dev_otp = state.get("account_application_dev_otp")
        if isinstance(dev_otp, dict) and dev_otp.get("application_ref") == ref and dev_otp.get("dev_otp_preview"):
            st.info(f"Synthetic Demo OTP (test preview only): **`{dev_otp['dev_otp_preview']}`**")
        otp_input = otp_c2.text_input("Enter 6-digit OTP", key=f"otp-code-input-{ref}", label_visibility="collapsed", placeholder="6-digit OTP")
        if otp_c3.button("Verify Mobile OTP", key=f"otp-verify-btn-{ref}"):
            try:
                ver = api.verify_account_application_mobile_otp(ref, otp_input)
                state["account_application_dev_otp"] = None
                if ver.get("application"):
                    state["account_application_cache"] = ver["application"]
                st.success("Mobile number verified (Synthetic Demo).")
                st.rerun()
            except APIError as exc:
                _handle_api_error(st, state, exc)



def _render_kyc_documents(st, api, state, current_app: dict | None):
    if current_app is None:
        st.info("No active account application draft found. Start an application in Open New Account first.")
        if st.button("Go to Open New Account", key="kyc-go-open-btn", type="primary"):
            _navigate_to(st, state, "Open New Account")
        return

    ref = current_app["application_ref"]
    if not current_app.get("account_type"):
        st.warning("Select an account type in Open New Account before uploading demonstration documents.")
        if st.button("Go to Open New Account", key="kyc-select-type-btn", type="primary"):
            _navigate_to(st, state, "Open New Account")
        return

    st.info(
        "Upload synthetic demonstration files only (PDF, PNG, or JPEG up to 2 MB). "
        "Files undergo local format, category and field checks, are stored under random server identifiers, "
        "never sent to any language model, and never verified against any government registry."
    )
    if notice := state.pop("kyc_chat_notice", None):
        st.success(notice)
    if st.button("Check and reuse my existing documents", key="kyc-reuse-existing"):
        try:
            with st.spinner("Checking your existing documents…"):
                updated = api.reuse_account_application_documents(ref)
            state["account_application_cache"] = updated
            state["kyc_chat_notice"] = f"Existing document check complete: {len(updated.get('reused_documents') or [])} document(s) associated. Review the checklist below."
            st.rerun()
        except APIError as exc:
            _handle_api_error(st, state, exc)

    all_doc_candidates = list(current_app.get("documents") or []) + list(current_app.get("optional_documents") or [])
    documents = [
        d for d in all_doc_candidates
        if d.get("required") or d.get("uploaded") or d.get("document_type") in {"PHOTOGRAPH_DEMO"}
    ]
    focus = state.get("account_application_step")
    focus_types = {
        "kyc_ovd": (current_app.get("fields") or {}).get("selected_ovd_type") or "AADHAAR_DEMO",
        "address_proof": "ADDRESS_PROOF_DEMO", "photograph": "PHOTOGRAPH_DEMO", "tax_declaration": "PAN_DEMO",
    }
    focus_type = focus_types.get(focus, focus)
    if any(doc["document_type"] == focus_type for doc in documents):
        documents.sort(key=lambda doc: doc["document_type"] != focus_type)
        st.info("Complete the highlighted document requirement below, then return to Review & Submit.")
    for doc in documents:
        doc_type = doc["document_type"]
        label = doc.get("label", doc_type)
        uploaded = bool(doc.get("uploaded"))
        with st.container(border=True):
            header_left, header_right = st.columns([3, 1.2])
            with header_left:
                display_status = str(doc.get("validation_status") or ("UPLOADED" if uploaded else ("MISSING" if doc.get("required") else "OPTIONAL"))).replace("_", " ").title()
                badge_html = f"<span class='acct-kyc-badge {'uploaded' if doc.get('eligible_for_demo') else 'required'}'>{html.escape(display_status)}</span>"
                st.markdown(
                    f"#### {html.escape(str(label))} &nbsp; {badge_html}",
                    unsafe_allow_html=True,
                )
                st.caption(doc.get("validation_message") or "Not verified with any external authority.")
                st.caption(f"Application: {ref} · Applicability: {'Required' if doc.get('required') else 'Optional'} · Verification: {doc.get('verification_status', 'NOT_VERIFIED').replace('_', ' ').title()}")
                if doc_type == "PHOTOGRAPH_DEMO":
                    st.caption("Photograph consent: upload only with applicant consent (PNG/JPEG, min 80x80 px).")
            with header_right:
                if uploaded:
                    st.caption(f"Type: `{doc.get('media_type')}`\n\nSize: {doc.get('size_bytes')} bytes")
                    if st.button("Remove Document", key=f"kyc-delete-{doc_type}", width="stretch"):
                        try:
                            updated = api.delete_account_application_document(ref, doc_type)
                            state["account_application_cache"] = updated
                            st.info(f"Removed {label}.")
                            st.rerun()
                        except APIError as exc:
                            _handle_api_error(st, state, exc)
                else:
                    if st.button(
                        f"Use Synthetic {doc_type} Sample",
                        key=f"kyc-sample-btn-{doc_type}",
                        width="stretch",
                        help="Generate and upload a valid synthetic demonstration file for this KYC slot",
                    ):
                        try:
                            sample_result = _synthetic_demo_pdf_bytes(doc_type, ref, current_app.get("fields"))
                            if isinstance(sample_result, tuple):
                                sample_bytes, sample_media = sample_result
                            else:
                                sample_bytes = sample_result
                                sample_media = "image/png" if doc_type == "PHOTOGRAPH_DEMO" else "application/pdf"
                            with st.spinner("Validating and saving synthetic test data…"):
                                updated = api.upload_account_application_document(
                                    ref, doc_type, sample_bytes, sample_media,
                                )
                            state["account_application_cache"] = updated
                            state["kyc_chat_notice"] = f"Synthetic {label} saved. It is not an identity document or government verification."
                            st.rerun()
                        except APIError as exc:
                            _handle_api_error(st, state, exc)

            accepted_exts = ["png", "jpg", "jpeg"] if doc_type == "PHOTOGRAPH_DEMO" else ["pdf", "png", "jpg", "jpeg"]
            file_obj = st.file_uploader(
                f"Select {label} file from computer ({'/'.join(accepted_exts).upper()} · Max 2 MB)",
                type=accepted_exts,
                key=f"kyc-uploader-{ref}-{doc_type}",
                help=f"This slot accepts {doc_type} content only. A fixture for another category will be rejected.",
            )
            if file_obj is not None:
                if st.button(f"Upload Selected {label}", key=f"kyc-upload-btn-{doc_type}", type="primary"):
                    try:
                        raw = file_obj.getvalue()
                        media_type = getattr(file_obj, "type", None) or "application/octet-stream"
                        with st.spinner("Validating and saving the selected document…"):
                            updated = api.upload_account_application_document(
                                ref, doc_type, raw, media_type,
                            )
                        state["account_application_cache"] = updated
                        state["kyc_chat_notice"] = f"{label} saved. Check its validation and verification status below."
                        st.rerun()
                    except APIError as exc:
                        _handle_api_error(st, state, exc)

    _render_requirements_checklist(st, current_app.get("requirements") or {})
    _render_validation_checklist(st, current_app.get("validation") or {})
    nav_back, nav_next = st.columns(2)
    if nav_back.button("← Back to Open New Account", key="kyc-back-btn", width="stretch"):
        _navigate_to(st, state, "Open New Account")
    if nav_next.button("Continue to Review & Submit →", key="kyc-next-btn", type="primary", width="stretch"):
        _navigate_to(st, state, "Review & Submit")


def _render_review_and_submit(st, api, state, current_app: dict | None):
    last_submitted = state.get("account_application_last_submitted")
    if isinstance(last_submitted, dict) and last_submitted.get("status") == "SUBMITTED":
        with st.container(border=True):
            st.success(
                f"Application `{last_submitted['application_ref']}` has been submitted "
                f"at {last_submitted.get('submitted_at')}."
            )
            st.caption(last_submitted.get("status_note", ""))
            if st.button("Go to Track Applications", key="review-go-track-btn", type="primary"):
                state["account_application_last_submitted"] = None
                _navigate_to(st, state, "Track Applications")

    if current_app is None:
        st.info("No active draft application is waiting for review.")
        if st.button("Go to Track Applications", key="review-empty-track-btn"):
            _navigate_to(st, state, "Track Applications")
        return

    ref = current_app["application_ref"]
    fields = current_app.get("fields") or {}
    validation = current_app.get("validation") or {}
    requirements = current_app.get("requirements") or {}
    docs = list(current_app.get("documents") or []) + [
        d for d in (current_app.get("optional_documents") or []) if d.get("uploaded")
    ]
    status = current_app.get("status", "DRAFT")
    acct_type = current_app.get("account_type") or "SAVINGS"
    city_state_pin = ", ".join(
        part for part in (fields.get("city"), fields.get("state"), fields.get("postal_code")) if part
    ) or "—"

    _render_readiness(st, state, current_app)

    _render_review_section(st, "1. Account information (Product & Policy)", [
        ("Application reference", ref),
        ("Account product", current_app.get("account_type_label")),
        ("Application status", status.replace("_", " ").title()),
        ("Policy version", requirements.get("policy_version") or "SYNTHETIC_ONBOARDING_V2"),
    ])
    _render_review_section(st, "2. Applicant information (Personal & Contact)", [
        ("Full name", fields.get("full_name")),
        ("Email", fields.get("email")),
        ("Mobile number", fields.get("phone")),
        (
            "Mobile verification",
            f"Verified (Synthetic Demo) at {fields.get('mobile_verified_at')}"
            if fields.get("mobile_verified")
            else "Unverified (Synthetic demo policy allows or requires OTP above)",
        ),
        ("Date of birth", fields.get("date_of_birth")),
        ("Employment category", fields.get("employment_category")),
    ])
    _render_review_section(st, "3. Address information (Residential & Supplementary)", [
        ("Street address", fields.get("address_line")),
        ("City, state and PIN", city_state_pin),
        (
            "OVD carries current address",
            "Yes" if fields.get("ovd_has_current_address", True) else "No — supplementary current address proof required",
        ),
    ])
    tax_mode = fields.get("tax_declaration_type") or "PAN"
    tax_rows = [("Tax declaration mode", "PAN" if tax_mode == "PAN" else "Form 60 Declaration (No PAN)")]
    if tax_mode == "FORM_60":
        f60 = fields.get("form60_data") or {}
        tax_rows.extend([
            ("Father / Spouse name", f60.get("father_or_spouse_name") or "Missing"),
            ("Declaration reason", f60.get("declaration_reason") or "Missing"),
            ("Agricultural / other income (INR)", f"{f60.get('agricultural_income_inr', '0.00')} / {f60.get('other_income_inr', '0.00')}"),
        ])
    _render_review_section(st, "4. Tax Declaration (PAN vs Form 60)", tax_rows)
    _render_review_section(st, "5. Officially Valid Document (OVD Choice)", [
        ("Selected OVD", fields.get("selected_ovd_type") or "AADHAAR_DEMO"),
        ("Regulatory note", "Aadhaar is never mandatory; any RBI-listed OVD demo fixture is accepted."),
    ])
    if acct_type == "SALARY":
        _render_review_section(st, "6. Product-Specific Profile (Salary Account)", [
            ("Employer name", fields.get("employer_name") or "Optional / Not provided"),
            ("Employment status", fields.get("employment_status") or "Optional / Not provided"),
            ("Employee identifier", fields.get("employee_identifier") or "Optional / Not provided"),
            ("Declared monthly income (INR)", fields.get("declared_monthly_income") or "Not provided"),
        ])
    elif acct_type == "CURRENT":
        _render_review_section(st, "6. Product-Specific Profile (Current Account)", [
            ("Business / entity name", fields.get("business_name") or "Optional / Not provided"),
            ("Business constitution", fields.get("business_type") or "Optional / Not provided"),
            ("Business address", fields.get("business_address") or "Optional / Not provided"),
            ("Nature of business", fields.get("nature_of_business") or "Optional / Not provided"),
            ("Registration type", fields.get("business_registration_type") or "Not provided"),
            ("Annual turnover band", fields.get("annual_turnover_band") or "Not provided"),
        ])
    else:
        _render_review_section(st, "6. Product-Specific Profile (Savings Account)", [
            ("Product scope", "Individual retail Savings Account — no employer or business entity required."),
        ])
    _render_review_section(st, "7. Initial Funding Declaration", [
        ("Declared amount (INR)", fields.get("initial_deposit_amount") or "0.00"),
        ("Settlement status", fields.get("initial_deposit_status") or "NOT_REQUIRED"),
        ("Funding notice", "Declaration only — VaaniShield does not execute real payment settlement."),
    ])
    _render_review_section(st, "8. Optional nominee summary", [
        ("Name", fields.get("nominee_name") or "None selected"),
        ("Relationship", fields.get("nominee_relationship") or ("Required for the supplied name" if fields.get("nominee_name") else "Not applicable")),
    ])
    with st.expander("9. KYC Documents Checklist"):
        st.markdown("#### 9. KYC Documents Checklist")
        _render_document_checklist(st, docs)
    _render_review_section(st, "10. Consents & Regulatory Disclaimers", [
        ("Synthetic demo disclosure", requirements.get("synthetic_disclaimer")),
        ("KYC consent", "Accepted" if fields.get("consent_accepted") else "Awaiting explicit customer confirmation"),
    ])

    st.markdown("### Final review actions")
    b1, b2 = st.columns(2)
    if b1.button("Edit application", key="review-fix-details-btn", width="stretch"):
        _navigate_to(st, state, "Open New Account")
    if b2.button("Go to KYC Documents", key="review-fix-kyc-btn", width="stretch"):
        _navigate_to(st, state, "KYC Documents")
    if not validation.get("is_valid"):
        st.info("Complete the requirements above to prepare your application for confirmation. Your draft and documents are saved.")
        return

    review_digest = current_app.get("review_digest") or state.get("account_application_review_digest")

    if status != "PENDING_CONFIRMATION" or not review_digest:
        with st.container(border=True):
            st.markdown("#### Save review for confirmation")
            st.write(
                "Save these reviewed details, then confirm submission on the next step. "
                "Any further edits will require a new review."
            )
            if st.button("Prepare Application for Confirmation", key="review-prepare-btn", type="primary"):
                try:
                    prepared = api.prepare_account_application_review(ref)
                    state["account_application_cache"] = prepared.get("application")
                    state["account_application_review_digest"] = prepared.get("review_digest")
                    st.rerun()
                except APIError as exc:
                    _handle_api_error(st, state, exc)
    else:
        with st.container(border=True):
            st.markdown("#### Step 2: Explicit Customer Confirmation Required")
            st.warning(
                "Review the summary carefully. Vaani AI cannot submit this application for you. "
                "Pressing **Confirm & Submit Application** below records your explicit confirmation."
            )
            c_submit, c_back = st.columns(2)
            if c_submit.button(
                "Confirm & Submit Application",
                key="review-confirm-submit-btn",
                type="primary",
                width="stretch",
            ):
                try:
                    with st.spinner("Submitting your reviewed application…"):
                        submitted_app = api.submit_account_application(
                            ref, confirmed=True, review_digest=review_digest,
                        )
                    state["account_application_last_submitted"] = submitted_app
                    state["account_chat_submitted_ref"] = submitted_app.get("application_ref")
                    state["account_application_review_target_ref"] = None
                    state["account_application_cache"] = None
                    state["account_application_review_digest"] = None
                    state["account_application_selected_ref"] = submitted_app.get("application_ref")
                    st.success(f"Application `{submitted_app['application_ref']}` submitted!")
                    st.rerun()
                except APIError as exc:
                    _handle_api_error(st, state, exc)
            if c_back.button("Return to Draft to Make Changes", key="review-return-draft-btn", width="stretch"):
                try:
                    draft_app = api.return_account_application_to_draft(ref)
                    state["account_application_cache"] = draft_app
                    state["account_application_review_digest"] = None
                    st.info("Application returned to DRAFT status.")
                    st.rerun()
                except APIError as exc:
                    _handle_api_error(st, state, exc)


def _render_track_applications(st, api, state, current_app: dict | None):
    st.caption("Submission → synthetic approval → confirmed account opening. Approval checks demo eligibility and document presence; it does not verify identity or connect to a bank.")

    include_archived = st.checkbox(
        "Show discarded drafts & archived applications",
        value=bool(state.get("account_application_include_archived", False)),
        key="track-include-archived-checkbox",
    )
    state["account_application_include_archived"] = include_archived

    try:
        listing = api.list_account_applications(limit=20, include_archived=include_archived)
    except APIError as exc:
        _handle_api_error(st, state, exc)
        return

    items = listing.get("items") or []
    if not items:
        st.info("No account applications match the current view for this demo profile.")
        if st.button("Go to Open New Account", key="track-start-new-btn", type="primary"):
            _navigate_to(st, state, "Open New Account")
        return

    timeline_ref = state.get("account_application_timeline_ref")
    cancel_ref = state.get("account_application_cancel_ref")

    for item in items:
        ref = item["application_ref"]
        status = item.get("status", "DRAFT")
        type_label = item.get("account_type_label") or "Account type not chosen"
        try:
            progress = max(0, min(100, int((item.get("progress") or {}).get("percent", 0))))
        except (TypeError, ValueError):
            progress = 0
        is_timeline_open = timeline_ref == ref
        is_cancel_open = cancel_ref == ref

        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([1.6, 1.5, 1.4, 1.3])
            c1.markdown(f"**`{ref}`**\n\n{type_label}")
            c2.markdown(
                f"**Status**\n\n{_status_pill_html(status)} &nbsp; **{progress}%**",
                unsafe_allow_html=True,
            )
            if item.get("is_archived"):
                c2.caption("Archived draft")
            ts_lines = [
                f"Created: {item.get('created_at')}",
                f"Updated: {item.get('updated_at')}",
                f"Submitted: {item.get('submitted_at') or 'Not submitted'}",
            ]
            if item.get("approved_at"):
                ts_lines.append(f"Approved: {item.get('approved_at')}")
            if item.get("cancelled_at"):
                ts_lines.append(f"Cancelled: {item.get('cancelled_at')} (from {item.get('cancelled_from_status')})")
            c3.caption("\n\n".join(ts_lines))
            c3.caption(item.get("status_note", ""))

            with c4:
                if status in {"DRAFT", "PENDING_CONFIRMATION"}:
                    target = "Review & Submit" if status == "PENDING_CONFIRMATION" else "Open New Account"
                    if st.button(f"Go to {target}", key=f"track-resume-{ref}", type="primary", width="stretch"):
                        state["account_application_cache"] = item
                        _navigate_to(st, state, target)
                if status == "SUBMITTED":
                    if st.button("Request synthetic approval", key=f"track-approve-{ref}", type="primary", width="stretch"):
                        try:
                            with st.spinner("Checking synthetic eligibility…"):
                                api.approve_account_application(ref, confirmed=True)
                            state["account_application_selected_ref"] = ref
                            st.rerun()
                        except APIError as exc:
                            _handle_api_error(st, state, exc)
                elif status == "APPROVED":
                    if st.button("Confirm & open synthetic account", key=f"track-provision-{ref}", type="primary", width="stretch"):
                        try:
                            with st.spinner("Creating your synthetic account…"):
                                api.provision_account_application(ref, confirmed=True)
                            state["account_application_selected_ref"] = ref
                            st.rerun()
                        except APIError as exc:
                            _handle_api_error(st, state, exc)
                elif status == "PROVISIONED" and item.get("account"):
                    if st.button("View in Accounts", key=f"track-accounts-{ref}", type="primary", width="stretch"):
                        request_navigation(state, "Banking Information", "Accounts")
                        st.rerun()

                timeline_label = "Hide Audit Timeline" if is_timeline_open else "View Audit Timeline"
                if st.button(timeline_label, key=f"track-detail-{ref}", width="stretch"):
                    state["account_application_selected_ref"] = ref
                    state["account_application_timeline_ref"] = None if is_timeline_open else ref
                    st.rerun()

                if item.get("can_cancel"):
                    cancel_btn_label = (
                        "Discard Draft" if status in {"DRAFT", "PENDING_CONFIRMATION"} else "Cancel Application"
                    )
                    if st.button(cancel_btn_label, key=f"track-cancel-open-{ref}", width="stretch"):
                        try:
                            prep = api.prepare_cancel_account_application(ref)
                            state["account_application_cancel_ref"] = ref
                            state["account_application_cancel_prep"] = prep
                            st.rerun()
                        except APIError as exc:
                            _handle_api_error(st, state, exc)

            if status == "CANCELLED" and item.get("cancellation_reason"):
                st.caption(f"Cancellation reason: {item['cancellation_reason']}")
            if status == "PROVISIONED":
                account = item.get("account")
                if account:
                    st.success(f"Synthetic {account['account_type']} account {account['account_number']} opened successfully.")
                    st.caption(f"Status: {account['status']} · Opened: {account['opened_at']} · Balance: INR {account['balance']:,.2f}")
                if item.get("cancellation_guidance"):
                    st.caption(item["cancellation_guidance"])
                    if st.button("Open Account Management for Closure", key=f"track-closure-nav-{ref}"):
                        request_navigation(state, "Banking Information", "Accounts")
                        st.rerun()

            if is_cancel_open:
                prep = state.get("account_application_cancel_prep") or {}
                with st.container(border=True):
                    action_title = "Confirm Draft Discard" if status in {"DRAFT", "PENDING_CONFIRMATION"} else "Confirm Application Cancellation"
                    st.markdown(f"##### {action_title} · `{ref}`")
                    st.warning(prep.get("warning_message") or "This action is recorded in the audit timeline and cannot be undone.")
                    requires_reason = bool(prep.get("requires_reason")) or status in {"SUBMITTED", "APPROVED"}
                    reason_val = st.text_input(
                        "Cancellation reason (required for submitted/approved)" if requires_reason else "Reason (optional)",
                        key=f"track-cancel-reason-{ref}",
                        placeholder="No longer needed / switching product",
                    )
                    confirm_chk = st.checkbox(
                        f"I explicitly confirm cancelling application {ref}.",
                        key=f"track-cancel-confirm-chk-{ref}",
                    )
                    cc1, cc2 = st.columns(2)
                    if cc1.button(
                        "Confirm Cancellation",
                        key=f"track-cancel-confirm-btn-{ref}",
                        type="primary",
                        width="stretch",
                    ):
                        if not confirm_chk:
                            st.warning("Tick the confirmation checkbox before proceeding.")
                        elif requires_reason and len(reason_val.strip()) < 3:
                            st.warning("Provide a cancellation reason (at least 3 characters).")
                        else:
                            try:
                                with st.spinner("Applying cancellation…"):
                                    api.cancel_account_application(
                                        ref,
                                        confirmed=True,
                                        reason=reason_val.strip() or None,
                                        cancellation_digest=prep.get("cancellation_digest"),
                                    )
                                state["account_application_cancel_ref"] = None
                                state["account_application_cancel_prep"] = None
                                state["account_application_cache"] = None
                                st.success(f"Application `{ref}` cancelled cleanly.")
                                st.rerun()
                            except APIError as exc:
                                _handle_api_error(st, state, exc)
                    if cc2.button("Keep Application", key=f"track-cancel-dismiss-{ref}", width="stretch"):
                        state["account_application_cancel_ref"] = None
                        state["account_application_cancel_prep"] = None
                        st.rerun()

            if is_timeline_open:
                with st.container(border=True):
                    st.markdown(f"#### Application Audit Timeline · `{ref}`")
                    try:
                        with st.spinner("Loading audit timeline…"):
                            timeline = api.get_account_application_timeline(ref)
                        st.caption(timeline.get("synthetic_notice", ""))
                        events = timeline.get("events") or []
                        if not events:
                            st.info("No audit events have been recorded for this application yet.")
                        for event in events:
                            ev_status = event.get("event_status") or "COMPLETED"
                            actor = event.get("actor_type") or "CUSTOMER"
                            ev_label = event.get("label") or event.get("event_type")
                            st.markdown(
                                f"**{event.get('occurred_at')}** · `{event.get('event_type')}` ({ev_label}) "
                                f"· Status: `{ev_status}` · Actor: `{actor}` — {event.get('summary')}"
                            )
                    except APIError as exc:
                        st.error("Unable to load audit timeline right now.")
                        _handle_api_error(st, state, exc)


def render(st, subfeature: str, api, state):
    try:
        current_payload = api.get_current_account_application()
        current_app = current_payload.get("application") if isinstance(current_payload, dict) else None
        state["account_application_cache"] = current_app
    except APIError as exc:
        _handle_api_error(st, state, exc)
        return

    review_target = state.get("account_application_review_target_ref")
    if subfeature == "Review & Submit" and review_target and (
        not current_app or current_app.get("application_ref") != review_target
    ):
        st.warning("The requested application is no longer the active draft. Check Track Applications before continuing.")
        return
    _render_step_header(st, state, subfeature, current_app)

    if subfeature == "Open New Account":
        try:
            options_data = api.get_account_application_options()
        except APIError as exc:
            _handle_api_error(st, state, exc)
            return
        _render_open_new_account(st, api, state, current_app, options_data)
    elif subfeature == "KYC Documents":
        _render_kyc_documents(st, api, state, current_app)
    elif subfeature == "Review & Submit":
        _render_review_and_submit(st, api, state, current_app)
    else:
        _render_track_applications(st, api, state, current_app)
