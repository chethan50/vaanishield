
import html
import os
import textwrap
from contextlib import nullcontext
from pathlib import Path
from dotenv import load_dotenv

import pandas as pd
import plotly.express as px
import streamlit as st

load_dotenv(override=False)

from frontend.api_client import APIError
from frontend.security_helpers import (
    fetch_kyc_status_summary,
    load_security_activity_rows,
)
from frontend.components.fintech_ui import (
    format_inr,
    get_category_icon,
    render_financial_health_html,
    render_kpi_card_html,
    render_overview_hero_html,
    render_stepper_html,
    render_transaction_card_html,
)
from frontend.components.floating_assistant import assistant_dock_is_visible, render_floating_assistant
from frontend.navigation import (
    FEATURE_SUBFEATURES,
    apply_pending_navigation,
    ensure_subfeature,
    page_key,
    request_navigation,
    set_subfeature,
    subfeature_state_key,
)
from frontend.pages import account_opening, customer_support, scam_detection
from frontend.pages.banking import load_dashboard_context, render_demo_scope_notice
from frontend.session_state import (
    initialize_session_state,
    mark_session_valid,
    on_sign_out,
    reset_conversation_state,
    session_validation_due,
    sign_out,
)

# --------------------------------------------------
# CONFIGURATION & DESIGN SYSTEM
# --------------------------------------------------

st.set_page_config(
    page_title="VaaniShield | Intelligent Banking Companion",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

styles_path = Path(__file__).parent.joinpath("assets", "styles.css")
if styles_path.exists():
    extra_styles = styles_path.read_text(encoding="utf-8")
    st.markdown(f"<style>{extra_styles}</style>", unsafe_allow_html=True)


# --------------------------------------------------
# API HELPERS
# --------------------------------------------------

def api_call(request, *args, **kwargs):
    try:
        return request(*args, **kwargs)
    except APIError as error:
        if error.status_code == 401:
            sign_out(st.session_state)
            st.warning("Your demo session expired. Sign in again to continue.")
            st.rerun()
        st.error("The demo dashboard data could not be loaded. Check that the API is running.")
        st.stop()


def normalize_collection(data):
    """Handle both list and dictionary API responses."""
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        if "value" in data:
            return data["value"]

    return []


def money(value):
    return format_inr(value)


initialize_session_state(st.session_state)
api = st.session_state.api_client

if not st.session_state.authenticated:
    if notice := st.session_state.pop("sign_out_notice", None):
        st.success(notice)

    _personas = {
        "arjun@example.com": {
            "initials": "CH",
            "first": "Chethan",
            "full": "Chethan",
            "role": "Primary Savings",
            "masked": "•••• 0001",
            "pwd": os.getenv("VAANISHIELD_DEMO_ARJUN_PASSWORD", ""),
        },
        "priya@example.com": {
            "initials": "PP",
            "first": "Priya",
            "full": "Priya Patel",
            "role": "Business Elite",
            "masked": "•••• 0002",
            "pwd": os.getenv("VAANISHIELD_DEMO_PRIYA_PASSWORD", ""),
        },
        "rahul@example.com": {
            "initials": "RV",
            "first": "Rahul",
            "full": "Rahul Verma",
            "role": "Smart Saver",
            "masked": "•••• 0003",
            "pwd": os.getenv("VAANISHIELD_DEMO_RAHUL_PASSWORD", ""),
        },
    }
    default_email = st.session_state.get("login_email", "arjun@example.com")
    default_pwd = st.session_state.get(
        "login_password",
        os.getenv("VAANISHIELD_DEMO_ARJUN_PASSWORD", ""),
    )
    active_persona = _personas.get(
        default_email.strip().lower(),
        {
            "initials": "VS",
            "first": "Demo",
            "full": "Demo Customer",
            "role": "Banking Account",
            "masked": "•••• 0000",
        },
    )

    st.markdown(
        textwrap.dedent("""
        <div class="vs-auth-topbar">
          <div class="vs-auth-brand">
            <span class="vs-auth-logo">🛡️</span>
            <div>
              <div class="vs-auth-brand-row"><b>VaaniShield</b> <span class="vs-version-pill">2.0</span></div>
              <div class="vs-auth-brand-sub">Voice-First AI Banking Companion</div>
            </div>
          </div>
          <div class="vs-auth-badges">
            <span class="vs-auth-lang-pill">🌐 English • ಕನ್ನಡ • हिन्दी</span>
            <span class="vs-auth-guard-pill"><span class="vs-dot-live"></span> AI Guard Live</span>
          </div>
        </div>
        """).strip(),
        unsafe_allow_html=True,
    )

    _, auth_center, _ = st.columns([1, 1.85, 1])
    with auth_center:
        with st.container(key="auth-stage"):
            st.markdown(
                textwrap.dedent(f"""
                <div class="vs-holo-card">
                  <div class="vs-holo-left">
                    <div class="vs-holo-icon">✦<span class="vs-holo-live-dot"></span></div>
                    <div>
                      <div class="vs-holo-name-row">
                        <span class="vs-holo-name">{html.escape(active_persona['full'])}</span>
                        <span class="vs-holo-acct">{html.escape(active_persona['masked'])}</span>
                      </div>
                      <div class="vs-holo-greet">Namaste {html.escape(active_persona['first'])} • Ready in English &amp; ಕನ್ನಡ</div>
                    </div>
                  </div>
                  <div class="vs-holo-eq" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>
                </div>
                """).strip(),
                unsafe_allow_html=True,
            )

            with st.container(key="auth-main-card"):
                st.markdown(
                    '<div class="vs-auth-sec-row"><span>1. SELECT DEMO PERSONA</span>'
                    '<span class="vs-auth-autofill-tag">Instant Autofill</span></div>',
                    unsafe_allow_html=True,
                )
                qc1, qc2, qc3 = st.columns(3, gap="small")
                for col, (p_email, p_meta) in zip((qc1, qc2, qc3), _personas.items()):
                    is_sel = default_email.strip().lower() == p_email
                    btn_key = f"persona_select_{p_meta['first'].lower()}"
                    with col:
                        with st.container(key=f"persona-card-{'active' if is_sel else 'idle'}-{p_meta['first'].lower()}"):
                            if st.button(
                                f"{p_meta['initials']}  {p_meta['first']}\n{p_meta['role']}",
                                key=btn_key,
                                use_container_width=True,
                                type="primary" if is_sel else "secondary",
                            ):
                                st.session_state["login_email"] = p_email
                                st.session_state["login_password"] = p_meta["pwd"]
                                # The fields keep whatever was typed in them, so refill them
                                # too (they are drawn below, so this is allowed here).
                                st.session_state["signin_email_field"] = p_email
                                st.session_state["signin_password_field"] = p_meta["pwd"]
                                st.rerun()

                st.markdown(
                    textwrap.dedent("""
                    <div class="vs-auth-sec-row" style="margin-top:0.85rem;"><span>2. CHOOSE VERIFICATION METHOD</span></div>
                    <div class="vs-verify-segmented">
                      <span class="vs-verify-opt active">🔑 Password</span>
                      <span class="vs-verify-opt" title="Voice wake-word available after sign-in">🎙️ Hey Vaani</span>
                      <span class="vs-verify-opt" title="Standard credential verification">🛡️ Passkey</span>
                    </div>
                    """).strip(),
                    unsafe_allow_html=True,
                )

                # The fields read only from session state (the persona buttons write it).
                st.session_state.setdefault("signin_email_field", default_email)
                st.session_state.setdefault("signin_password_field", default_pwd)
                with st.form("demo_sign_in"):
                    email_val = st.text_input("Registered Email Address", key="signin_email_field")
                    pwd_val = st.text_input("Password", type="password", key="signin_password_field")
                    submitted = st.form_submit_button(
                        f"🔒  Sign In as {active_persona['first']}  →",
                        key="signin_submit_button",
                        type="primary",
                        use_container_width=True,
                    )

                if submitted:
                    clean_email = email_val.strip()
                    clean_pwd = pwd_val.strip()
                    if not clean_email or not clean_pwd:
                        st.error("Please enter both your email address and password.")
                    else:
                        try:
                            profile = api.demo_login(clean_email, clean_pwd)
                            mark_session_valid(st.session_state, profile)
                            reset_conversation_state(st.session_state)
                            st.rerun()
                        except APIError as error:
                            st.error(
                                f"Authentication failed: {str(error).strip() or 'Invalid email or password.'}"
                            )

            st.markdown(
                textwrap.dedent("""
                <div class="vs-auth-footer-audit">
                  <span class="vs-audit-icon">🛡️</span>
                  <div>
                    <b>Bank-Grade Cryptographic Audit:</b> Salted 100,000-iteration PBKDF2-SHA256 verification.
                    Every login event is logged with device, IP, and UTC/IST timestamp.
                  </div>
                </div>
                """).strip(),
                unsafe_allow_html=True,
            )
    st.stop()

if session_validation_due(st.session_state):
    try:
        mark_session_valid(st.session_state, api.get_demo_session())
    except APIError as error:
        if error.status_code == 401:
            sign_out(st.session_state)
            st.warning("Your demo session expired. Sign in again to continue.")
            st.rerun()
        st.error("The demo session could not be verified. Please try again shortly.")
        st.stop()

apply_pending_navigation(st.session_state)
if st.query_params.get("copilot") == "open":
    st.session_state["assistant_open"] = True
if st.query_params.get("history_open") == "true":
    st.session_state["assistant_open"] = True
    st.session_state["expand_history_for_demo"] = True
profile_name = st.session_state.customer.get("display_name", "Demo customer")

# ==================================================
# LEVEL 1 — TOP HEADER (FULL-WIDTH BRAND & IDENTITY)
# ==================================================
_header_copilot_open = assistant_dock_is_visible(st.session_state)
with st.container(key="profile-header-copilot-open" if _header_copilot_open else "profile-header"):
    if _header_copilot_open:
        brand, identity = st.columns([1.05, 1.45], vertical_alignment="center")
        notif_col, demo_badge, copilot_action = st.columns([1.0, 1.3, 1.35], vertical_alignment="center")
    else:
        brand, identity, notif_col, demo_badge, copilot_action = st.columns(
            [1.85, 2.4, 1.05, 1.25, 1.55], vertical_alignment="center"
        )
        # Occupy the slot the panel-open layout uses for its second row, so that
        # row is replaced immediately instead of lingering while the page reruns.
        st.empty()
    with brand:
        st.markdown(
            "<div class='brand-lockup vs3-header-brand'><span class='brand-mark'>V</span>"
            "<span><b>VaaniShield</b><small>Banking, done by voice</small></span></div>",
            unsafe_allow_html=True,
        )
    with identity:
        from datetime import datetime, timezone, timedelta
        from frontend.session_state import first_name, part_of_day
        tz_ist = timezone(timedelta(hours=5, minutes=30))
        safe_greeting_text = html.escape(f"Good {part_of_day()}, {first_name(profile_name)}!")

        st.markdown(
            f"<div class='profile-identity'><strong>{safe_greeting_text}</strong>"
            f"<span>{datetime.now(tz_ist).strftime('%A, %d %B %Y')}</span></div>",
            unsafe_allow_html=True,
        )
    with notif_col:
        try:
            notif_resp = api.get_notifications()
            notifications = notif_resp.get("notifications", [])
            unread_count = int(notif_resp.get("unread_count", 0))
        except Exception:
            notifications = []
            unread_count = 0

        bell_label = f"🔔 ({unread_count})" if unread_count > 0 else "🔔"
        with st.popover(bell_label, help="Notification Center", width="stretch"):
            # Title and "Mark all read" share one row; each button sizes to its own label.
            with st.container(horizontal=True, vertical_alignment="center", key="notif_header"):
                notif_badge = (
                    f'<span class="notif-badge">{unread_count} new</span>'
                    if unread_count > 0
                    else ""
                )
                st.markdown(
                    f"**Notifications** {notif_badge}".strip(),
                    unsafe_allow_html=True,
                    width="stretch",
                )
                if unread_count > 0:
                    if st.button("✓ Mark all read", key="btn_notif_mark_all", type="secondary", width="content"):
                        try:
                            api.mark_all_notifications_read()
                            st.rerun()
                        except Exception:
                            pass

            if not notifications:
                st.caption("No notifications yet.")
            else:
                with st.container(height=360):
                    category_icons = {
                        "loan": "📑",
                        "transaction": "💳",
                        "support": "🎫",
                        "security": "🛡️",
                    }
                    # Routine sign-in notices are grouped into one line so scam/SMS
                    # alerts and account events stay visible at the top.
                    signins = [
                        n for n in notifications
                        if "sign-in" in str(n.get("title", "")).casefold()
                        or "signin" in str(n.get("title", "")).casefold().replace(" ", "")
                    ]
                    signin_ids = {id(n) for n in signins}
                    notifications = [n for n in notifications if id(n) not in signin_ids]
                    if signins:
                        unread_signins = [n for n in signins if not n.get("is_read")]
                        latest = html.escape(str(signins[0].get("message", ""))[:110])
                        st.markdown(
                            f"<div class='notif-group-signin'>🔐 <b>{len(signins)} sign-in notices</b>"
                            f"{f' · {len(unread_signins)} unread' if unread_signins else ''}<br><small>Latest: {latest}</small></div>",
                            unsafe_allow_html=True,
                        )
                        if unread_signins and st.button(
                            "✓ Mark sign-ins read", key="btn_read_signins",
                            help="Mark sign-in notices read", width="content",
                        ):
                            for n in unread_signins:
                                raw = n.get("id") or n.get("notification_id")
                                if raw:
                                    try:
                                        api.mark_notification_read(str(raw))
                                    except Exception:
                                        pass
                            st.rerun()
                    for idx, notif in enumerate(notifications):
                        raw_id = notif.get("id") or notif.get("notification_id")
                        n_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
                        btn_key = f"btn_read_{n_id}_{idx}" if n_id else f"btn_read_pos_{idx}"
                        n_cat = str(notif.get("category", "banking") or "banking")
                        icon = category_icons.get(n_cat, "🔔")
                        is_unread = not bool(notif.get("is_read"))
                        unread_class = "notif-unread" if is_unread else "notif-read"
                        unread_dot = '<span class="notif-dot">●</span>' if is_unread else ''
                        safe_title = html.escape(str(notif.get("title", "Alert") or "Alert"))
                        safe_msg = html.escape(str(notif.get("message", "") or ""))
                        safe_created_meta = html.escape(str(notif.get("created_at", ""))[:16].replace("T", " "))
                        safe_cat_upper = html.escape(n_cat.upper())

                        # Card on its own row with its actions underneath, so nothing is squeezed.
                        st.markdown(
                            f"""
                            <div class="notif-item {unread_class}">
                              <div class="notif-title-row">
                                <span class="notif-icon">{icon}</span>
                                <span class="notif-title"><b>{safe_title}</b></span>
                                {unread_dot}
                              </div>
                              <div class="notif-msg">{safe_msg}</div>
                              <div class="notif-meta"><small>{safe_created_meta} · {safe_cat_upper}</small></div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                        sms_report_id = (
                            scam_detection.sms_report_id_from_notification(notif)
                            if n_cat == "security_alert" else None
                        )
                        if not sms_report_id and not is_unread:
                            continue
                        with st.container(horizontal=True, key=f"notif_actions_{idx}"):
                            if sms_report_id and st.button(
                                "🔍 View analysis", key=f"btn_notif_view_analysis_{n_id}_{idx}", width="content"
                            ):
                                if scam_detection.queue_sms_report_navigation(st.session_state, notif):
                                    st.rerun()
                            if is_unread:
                                if st.button("✓ Mark read", key=btn_key, help="Mark as read", width="content"):
                                    try:
                                        if n_id:
                                            api.mark_notification_read(n_id)
                                        st.rerun()
                                    except Exception:
                                        pass
    with demo_badge:
        st.markdown("<div class='demo-badge' title='All balances and transactions are synthetic demo data'>Demo data</div>", unsafe_allow_html=True)
    with copilot_action:
        if st.button(
            "✦ Ask Vaani",
            key="header-copilot-toggle",
            type="secondary",
            width="stretch",
            help="Open or close the Vaani AI panel",
        ):
            st.session_state["assistant_open"] = True
            st.rerun()

# Panel-independent wake-word listener (toolbar docks inside Vaani AI when open).
from frontend.components.wake_word import render_wake_word_listener
render_wake_word_listener(st, st.session_state, api)

# ==================================================
# LEVEL 2 — MAIN FEATURE NAVIGATION BAR (HORIZONTAL)
# ==================================================
main_features = list(FEATURE_SUBFEATURES.keys())
current_feature = st.session_state.get("main_feature", "Banking Information")
if current_feature not in main_features:
    current_feature = "Banking Information"
    st.session_state["main_feature"] = current_feature

feature_icons = {
    "Banking Information": "🏛️",
    "Financial Intelligence": "📊",
    "Scam Detection": "🛡️",
    "Customer Support": "💬",
    "Account Opening Assistant": "📝",
}
feature_display = {
    "Banking Information": ("Banking", ""),
    "Financial Intelligence": ("Insights", ""),
    "Scam Detection": ("Fraud Shield", ""),
    "Customer Support": ("Support", ""),
    "Account Opening Assistant": ("Open an Account", ""),
}

is_copilot_open = assistant_dock_is_visible(st.session_state)
nav_container_key = "main-nav-container-copilot-open" if is_copilot_open else "main-nav-container"

# Account opening lives under Banking: it has no top-level tab of its own.
top_features = [feat for feat in main_features if feat != "Account Opening Assistant"]
with st.container(key=nav_container_key):
    nav_cols = st.columns(len(top_features), gap="small")
    for col, feat in zip(nav_cols, top_features):
        with col:
            is_active = (feat == current_feature) or (
                feat == "Banking Information" and current_feature == "Account Opening Assistant"
            )
            btn_type = "primary" if is_active else "secondary"
            btn_icon = feature_icons.get(feat, "•")
            disp_title, disp_sub = feature_display.get(feat, (feat, ""))
            btn_label = disp_title
            if st.button(btn_label, key=f"nav_feat_{feat}", type=btn_type, width="stretch"):
                if feat != current_feature:
                    request_navigation(st.session_state, feat, FEATURE_SUBFEATURES[feat][0])
                    st.rerun()

feature = current_feature

# ==================================================
# LEVEL 3 — CONTEXTUAL SUBFEATURE SIDEBAR (LEFT)
# ==================================================
with st.sidebar:
    st.markdown(
        "<div class='sidebar-brand'><span class='sidebar-brand-mark'>🛡️</span>"
        "<span><span class='sidebar-brand-name'>VaaniShield</span>"
        "<span class='sidebar-brand-tag'>INTELLIGENT BANKING</span></span></div>",
        unsafe_allow_html=True,
    )

    name_parts = [p for p in str(profile_name).split() if p]
    initials = "".join(p[0].upper() for p in name_parts[:2]) or "VS"
    st.markdown(
        f"<div class='sidebar-user-card'>"
        f"<div class='sidebar-avatar'>{html.escape(initials)}</div>"
        f"<div class='sidebar-user-meta'><strong>{html.escape(profile_name)}</strong>"
        f"<span class='sidebar-verified'><span class='vs-dot-live'></span> Verified Account</span></div>"
        f"</div>",
        unsafe_allow_html=True,
    )

    st.markdown(
        "<div class='sidebar-sections-heading'>BANKING SECTIONS</div>",
        unsafe_allow_html=True,
    )

    current_subfeature = ensure_subfeature(st.session_state, feature)
    subfeatures = FEATURE_SUBFEATURES[feature]

    # One consistent Material icon set for the sidebar (replaces mixed emojis).
    subfeature_icons = {
        "Overview": "space_dashboard",
        "Accounts": "account_balance_wallet",
        "Transactions": "receipt_long",
        "Cards": "credit_card",
        "Loans": "request_quote",
        "Open an Account": "person_add",
        "Spending Analysis": "insights",
        "Category Analysis": "donut_large",
        "Merchant Analysis": "storefront",
        "Monthly Comparison": "compare_arrows",
        "Budgets & Recommendations": "savings",
        "Message Analysis": "sms",
        "Call Analysis": "call",
        "Transaction Risk": "gpp_maybe",
        "Investigations": "policy",
        "Analysis Reports": "summarize",
        "Ask Support Assistant": "support_agent",
        "Create Support Ticket": "confirmation_number",
        "Track Complaints": "track_changes",
        "Resolution Assistance": "handshake",
        "Open New Account": "edit_note",
        "KYC Documents": "badge",
        "Review & Submit": "task_alt",
        "Track Applications": "pending_actions",
    }

    def _icon(name):
        return f":material/{subfeature_icons.get(name, 'chevron_right')}:"

    in_account_opening = feature == "Account Opening Assistant"
    # Banking and account opening share one sidebar: Open an Account sits under
    # Banking, with its own steps nested beneath it while it is open.
    sidebar_feature = "Banking Information" if in_account_opening else feature
    sidebar_items = list(FEATURE_SUBFEATURES[sidebar_feature])
    if sidebar_feature == "Banking Information":
        sidebar_items.append("Open an Account")

    for item in sidebar_items:
        if item == "Open an Account":
            is_active = in_account_opening
            if st.button(
                "Open an Account",
                icon=_icon("Open an Account"),
                key="sidebar_subnav_open_account",
                type="primary" if is_active else "secondary",
                width="stretch",
            ):
                if not in_account_opening:
                    request_navigation(st.session_state, "Account Opening Assistant", "Open New Account")
                    st.rerun()
            if in_account_opening:
                with st.container(key="sidebar-account-steps"):
                    for step in subfeatures:
                        if st.button(
                            step,
                            icon=_icon(step),
                            key=f"sidebar_subnav_{feature}_{step}",
                            type="primary" if step == current_subfeature else "secondary",
                            width="stretch",
                        ):
                            if step != current_subfeature:
                                request_navigation(st.session_state, feature, step)
                                st.rerun()
            continue
        is_active = (item == current_subfeature) and not in_account_opening
        btn_type = "primary" if is_active else "secondary"
        if st.button(
            item,
            icon=_icon(item),
            key=f"sidebar_subnav_{sidebar_feature}_{item}",
            type=btn_type,
            width="stretch",
        ):
            if in_account_opening or item != current_subfeature:
                request_navigation(st.session_state, sidebar_feature, item)
                st.rerun()

    subfeature = current_subfeature
    page = page_key(feature, subfeature)

    st.divider()

    with st.popover("⚙️ Preferences", width="stretch"):
        st.markdown("**Assistant preferences**")
        from frontend.session_state import (
            RESPONSE_LANGUAGE_OPTIONS_FULL,
            on_sidebar_language_change,
        )
        st.selectbox(
            "Response language",
            RESPONSE_LANGUAGE_OPTIONS_FULL,
            key="sidebar_assistant_language",
            on_change=on_sidebar_language_change,
            help="Explicit language choice overrides input speech and automatic detection.",
        )
        st.caption("Explicit language selection takes absolute priority over user input language and auto-detection.")

        st.divider()
        st.markdown("**Voice Wake-Word**")
        from frontend.session_state import on_wake_preference_change
        st.toggle(
            'Automatic "Hey Vaani" listening',
            key="wake_word_auto_enabled",
            on_change=on_wake_preference_change,
            help='When enabled and microphone access is granted, "Hey Vaani" activates automatically in active tabs.',
        )
        st.caption(
            'Automatically listens for "Hey Vaani" when this tab is active and microphone access is permitted.'
        )

        st.divider()
        st.markdown("**Voice ID**")
        from frontend.components.voice_id import voice_id_dialog, voice_id_summary
        st.caption(voice_id_summary(api))
        if msg := st.session_state.pop("voice_id_message", None):
            st.caption(msg)
        if st.button("🎙️ Teach Vaani my voice", key="voice_id_open", width="stretch"):
            voice_id_dialog(api)

    with st.popover("👤 Demo Profile", width="stretch"):
        st.markdown(f"**{profile_name}**")
        st.caption("This session uses a synthetic VaaniShield demo identity.")
        st.caption("Demo data is not connected to a real bank account.")
        st.button("Sign out", key="sidebar_sign_out", width="stretch", on_click=on_sign_out)
        if error := st.session_state.get("sign_out_error"):
            st.error(error)


# --------------------------------------------------
# LOAD AUTHENTICATED SELF-SERVICE DATA FOR EXISTING DASHBOARD VIEWS
# --------------------------------------------------

if feature in {"Banking Information", "Financial Intelligence"}:
    customer = {}
    banking = {}
    financial = {"insights": []}
    advisory = {}
    accounts = transactions = cards = loans = []
    categories = merchants = []
    balance = 0
    summary = {}

    if page == "Overview":
        context = api_call(load_dashboard_context, api)
        customer = context["customer"]
        banking = context["banking"]
        financial = context["financial_intelligence"]
        advisory = context["financial_advisory"]
        accounts = normalize_collection(banking["account_balance"])
        transactions = normalize_collection(banking["recent_transactions"])
        balance = sum(account.get("balance", 0) for account in accounts)
        summary = financial["summary"]
    elif page == "Accounts":
        accounts = normalize_collection(api_call(api.get_my_accounts))
    elif page == "Transactions":
        transactions = normalize_collection(api_call(api.get_my_transactions, 100))
        accounts = normalize_collection(api_call(api.get_my_accounts))
    elif page == "Cards":
        cards = normalize_collection(api_call(api.get_my_cards))
    elif page == "Loans":
        loans = normalize_collection(api_call(api.get_my_loans))
    elif page == "Spending Analysis":
        financial = api_call(api.get_my_financial_summary)
        summary = financial
        categories = normalize_collection(api_call(api.get_my_financial_categories))
        advisory = {"spending_comparison": api_call(api.get_my_monthly_comparison)}
        monthly_series = normalize_collection(api_call(api.get_my_financial_monthly_series))
    elif page == "Category Analysis":
        categories = normalize_collection(api_call(api.get_my_financial_categories))
        financial = api_call(api.get_my_financial_summary)
        summary = financial
    elif page == "Merchant Analysis":
        merchants = normalize_collection(api_call(api.get_my_financial_merchants, 10))
        financial = api_call(api.get_my_financial_summary)
        summary = financial
    elif page == "Monthly Comparison":
        financial = api_call(api.get_my_financial_summary)
        summary = financial
        advisory = {
            "spending_comparison": api_call(api.get_my_monthly_comparison)
        }
        monthly_series = normalize_collection(api_call(api.get_my_financial_monthly_series))
    elif page == "Budgets & Recommendations":
        advisory = api_call(api.get_my_financial_advisory)
        financial = api_call(api.get_my_financial_summary)
        summary = financial
else:
    customer = st.session_state.customer
    banking = financial = advisory = {}
    accounts = transactions = cards = loans = []
    balance = 0
    summary = {}

# Dynamic shared responsive workspace container:
# Automatically reserves horizontal space on the right when Vaani AI Copilot opens,
# and restores full-width layout when Copilot closes, across all banking sections.
is_copilot_open = assistant_dock_is_visible(st.session_state)
workspace_key = "banking-workspace-copilot-open" if is_copilot_open else "banking-workspace-copilot-closed"
with st.container(key=workspace_key):
    if feature in {"Banking Information", "Financial Intelligence"}:
        render_demo_scope_notice(st, "Banking" if feature == "Banking Information" else "Financial intelligence")
    # CENTRAL FEATURE WORKSPACE
    # --------------------------------------------------
    st.markdown(
        f"<div class='page-heading'><span>{html.escape(str(feature))}</span><strong>{html.escape(str(subfeature))}</strong></div>",
        unsafe_allow_html=True,
    )
    st.write("")
    
    
    # --------------------------------------------------
    # OVERVIEW PAGE
    # --------------------------------------------------
    
    if feature == "Scam Detection":
        scam_detection.render(st, subfeature, api, st.session_state)
    
    elif feature == "Customer Support":
        customer_support.render(st, subfeature, api, st.session_state)
    
    elif feature == "Account Opening Assistant" or page in account_opening.ACCOUNT_SUBFEATURES:
        account_opening.render(st, subfeature, api, st.session_state)
    
    elif page == "Overview":
    
        is_visible = bool(st.session_state.setdefault("balance_visible", True))
        primary_acct = accounts[0] if accounts else {}
        savings_rate = float(advisory.get("savings_analysis", {}).get("savings_rate", 0) or 0)
        monthly_inflow = float(customer.get("monthly_income", 0) or 0)
        _month_cmp = advisory.get("spending_comparison", {}) or {}
        total_spent = float(_month_cmp.get("current_spending", summary.get("total_spent", 0)) or 0)
        tx_count = int(_month_cmp.get("current_transaction_count", summary.get("transaction_count", len(transactions))) or 0)
        _prev_spent = float(_month_cmp.get("previous_spending", 0) or 0)

        def _render_overview_hero():
            with st.container(key="overview-hero-shell"):
                hero_col, vis_col = st.columns([6.5, 1.0], gap="small")
                with hero_col:
                    st.markdown(
                        render_overview_hero_html(
                            balance=balance,
                            account_number=primary_acct.get("account_number", "0001"),
                            account_type=primary_acct.get("account_type", "SAVINGS"),
                            is_visible=is_visible,
                            status=primary_acct.get("status", "ACTIVE"),
                        ),
                        unsafe_allow_html=True,
                    )
                with vis_col:
                    vis_label = "🙈" if is_visible else "👁️"
                    if st.button(vis_label, key="toggle-balance-vis-btn", width="stretch", help="Toggle balance visibility"):
                        st.session_state["balance_visible"] = not is_visible
                        st.rerun()
                h_act1, h_act2, h_act3 = st.columns([1.0, 1.12, 1.18], gap="small")
                with h_act1:
                    if st.button("➤ Transfer", key="quick-tx-explorer-btn", width="stretch", type="primary"):
                        request_navigation(st.session_state, "Banking Information", "Transactions")
                        st.rerun()
                with h_act2:
                    if st.button("＋ Add Money", key="quick-open-account-btn", width="stretch"):
                        request_navigation(st.session_state, "Account Opening Assistant", "Open New Account")
                        st.rerun()
                with h_act3:
                    if st.button("📄 Statement", key="quick-statement-btn", width="stretch"):
                        request_navigation(st.session_state, "Banking Information", "Accounts")
                        st.rerun()

        def _render_overview_kpis_and_health():
            with st.container(key="overview-kpi-cluster"):
                k1, k2, k3 = st.columns(3, gap="small")
                with k1:
                    st.markdown(
                        render_kpi_card_html(
                            "Monthly Inflow",
                            money(monthly_inflow) if is_visible else "₹ ••••••",
                            "Verified payroll inflow",
                            "↙",
                            accent="emerald",
                        ),
                        unsafe_allow_html=True,
                    )
                with k2:
                    st.markdown(
                        render_kpi_card_html(
                            "Spent this month",
                            money(total_spent) if is_visible else "₹ ••••••",
                            (f"{tx_count} payments · last month {money(_prev_spent)}" if _prev_spent else f"{tx_count} payments"),
                            "↗",
                            accent="violet",
                        ),
                        unsafe_allow_html=True,
                    )
                with k3:
                    tier_label = ("On track" if savings_rate >= 20 else "Below 20% target" if savings_rate >= 0
                                  else "Spending above income")
                    st.markdown(
                        render_kpi_card_html(
                            "Saved this month",
                            f"{savings_rate:.1f}%",
                            tier_label,
                            "📈",
                            accent="emerald",
                        ),
                        unsafe_allow_html=True,
                    )

            budget = advisory.get("budget_analysis", {})
            st.markdown(
                render_financial_health_html(
                    needs_amt=budget.get("needs_spending", 0),
                    wants_amt=budget.get("wants_spending", 0),
                    savings_rate=savings_rate,
                    total_spent=total_spent,
                ),
                unsafe_allow_html=True,
            )

        if is_copilot_open:
            _render_overview_hero()
            _render_overview_kpis_and_health()
        else:
            ov_left, ov_right = st.columns([1.05, 1.35], gap="medium")
            with ov_left:
                _render_overview_hero()
            with ov_right:
                _render_overview_kpis_and_health()
        st.write("")
    
        left, right = st.columns([1.6, 1], gap="medium")
    
        with left:
            with st.container(key="overview-recent-tx-panel"):
                tx_hdr_left, tx_hdr_right = st.columns([1.9, 1.25], vertical_alignment="center")
                with tx_hdr_left:
                    st.markdown("### Recent Transactions")
                with tx_hdr_right:
                    if st.button("Explore all →", key="view-all-tx-link", width="stretch"):
                        request_navigation(st.session_state, "Banking Information", "Transactions")
                        st.rerun()
        
                if transactions:
                    for tx in transactions[:6]:
                        st.markdown(
                            render_transaction_card_html(
                                merchant=tx.get("merchant", "Merchant"),
                                amount=tx.get("amount", 0),
                                date_str=tx.get("transaction_date", ""),
                                category=tx.get("category", "General"),
                                status=tx.get("status", "SUCCESS"),
                                tx_type=tx.get("transaction_type", "DEBIT"),
                                ref_id=tx.get("reference_id"),
                            ),
                            unsafe_allow_html=True,
                        )
                else:
                    st.info("No transactions available.")
    
        with right:
            with st.container(key="overview-active-accts-panel"):
                st.markdown("### Active Accounts")
                for account in accounts:
                    acc_t = html.escape(str(account.get("account_type", "SAVINGS")))
                    raw_acc_s = str(account.get("status", "ACTIVE"))
                    acc_s = html.escape(raw_acc_s)
                    acc_s_cls = "".join(ch for ch in raw_acc_s.lower() if ch.isalnum() or ch in "-_") or "active"
                    masked = html.escape(f"•••• •••• •••• {str(account.get('account_number', ''))[-4:]}")
                    bal_str = html.escape(money(account.get("balance", 0))) if is_visible else "₹ ••••••••"
                    st.markdown(
                        textwrap.dedent(f"""
                        <div class="acct-summary-item" style="margin-bottom:0.65rem;">
                          <div style="display:flex;justify-content:space-between;align-items:center;">
                            <span class="acct-label">{acc_t} ACCOUNT</span>
                            <span class="acct-status-pill status-{acc_s_cls}">{acc_s}</span>
                          </div>
                          <span style="font-family:'Space Grotesk',monospace;font-size:0.9rem;color:var(--text-muted);">{masked}</span>
                          <div class="tabular-nums" style="font:700 1.25rem 'Space Grotesk',sans-serif;color:var(--text-primary);margin-top:0.35rem;">{bal_str}</div>
                        </div>
                        """).strip(),
                        unsafe_allow_html=True,
                    )
    
    
    # --------------------------------------------------
    # TRANSACTIONS & ACCOUNTS PAGES
    # --------------------------------------------------
    
    elif page == "Accounts":
        st.markdown(
            '<div class="caption-muted">Review balances, account numbers, operational statuses, and linked services.</div>',
            unsafe_allow_html=True,
        )
    
        if accounts:
            acc_cols = st.columns(min(len(accounts), 2))
            for idx, acc in enumerate(accounts):
                with acc_cols[idx % 2]:
                    acc_t = html.escape(str(acc.get("account_type", "SAVINGS")).upper())
                    raw_acc_s = str(acc.get("status", "ACTIVE"))
                    acc_s = html.escape(raw_acc_s)
                    acc_s_cls = "".join(ch for ch in raw_acc_s.lower() if ch.isalnum() or ch in "-_") or "active"
                    raw_num = str(acc.get("account_number", ""))
                    masked = html.escape(f"•••• •••• •••• {raw_num[-4:]}" if len(raw_num) >= 4 else raw_num)
                    bal = html.escape(money(acc.get("balance", 0)))
    
                    st.markdown(
                        textwrap.dedent(f"""
                        <div class="acct-summary-item" style="padding:1.25rem 1.4rem;margin-bottom:1rem;background:#FFFFFF;border:1px solid var(--border-light);box-shadow:var(--shadow-sm);border-radius:var(--radius-lg);box-sizing:border-box;">
                          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.75rem;">
                            <span class="acct-label" style="color:var(--primary-violet);font-size:0.72rem;font-weight:800;letter-spacing:1.2px;">VAANISHIELD {acc_t}</span>
                            <span class="acct-status-pill status-{acc_s_cls}">{acc_s}</span>
                          </div>
                          <span style="font-family:'Space Grotesk',monospace;font-size:clamp(0.95rem, 1.4vw, 1.15rem);letter-spacing:2px;color:var(--text-muted);word-break:break-word;">{masked}</span>
                          <div style="font:700 clamp(1.35rem, 2vw, 1.65rem) 'Space Grotesk',sans-serif;color:var(--text-primary);margin:0.5rem 0 0.75rem;word-break:break-word;">{bal}</div>
                          <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(140px, 1fr));gap:0.6rem;padding-top:0.75rem;border-top:1px solid var(--border-light);font-size:0.78rem;color:var(--text-muted);">
                            <div>Opened: <b style="color:var(--text-primary);">{html.escape(str(acc.get('opened_at') or 'Not recorded'))}</b></div>
                            <div>Application: <b style="color:var(--primary-violet);">{html.escape(str(acc.get('source_application_ref') or 'Existing synthetic account'))}</b></div>
                          </div>
                        </div>
                        """).strip(),
                        unsafe_allow_html=True,
                    )
    
            st.markdown("### Account Directory")
            account_rows = [
                {
                    "Account Type": account.get("account_type"),
                    "Account Number": account.get("account_number"),
                    "Balance": money(account.get("balance", 0)),
                    "Status": account.get("status"),
                    "Currency": "INR",
                    "Opened": account.get("opened_at") or "Not recorded",
                    "Application": account.get("source_application_ref") or "Existing synthetic account",
                }
                for account in accounts
            ]
            st.dataframe(pd.DataFrame(account_rows), width="stretch", hide_index=True)

            selectable_accounts = [acc for acc in accounts if acc.get("account_ref")]
            if selectable_accounts:
                st.markdown("### Account Details, Transactions & Statements")
                account_labels = {
                    f"{acc.get('account_type', 'ACCOUNT')} ({acc.get('account_number', '')})": acc["account_ref"]
                    for acc in selectable_accounts
                }
                chosen_label = st.selectbox(
                    "Select an account to inspect",
                    list(account_labels.keys()),
                    key="accounts-inspect-select",
                )
                chosen_ref = account_labels[chosen_label]
                detail = api_call(api.get_my_account_detail, chosen_ref)
                if isinstance(detail, dict) and detail:
                    d1, d2, d3, d4 = st.columns(4)
                    d1.metric("Account Type", str(detail.get("account_type") or "-"))
                    d2.metric("Balance", money(detail.get("balance", 0)))
                    d3.metric("Status", str(detail.get("status") or "-"))
                    d4.metric("Account Number", str(detail.get("account_number") or "-"))
                    st.caption(
                        f"Reference: {detail.get('account_ref')} | "
                        f"Opened: {detail.get('opened_at') or 'Not recorded'} | "
                        f"Source Application: {detail.get('source_application_ref') or 'Existing synthetic account'}"
                    )

                    st.markdown("#### Account Security & Lifecycle (Synthetic Demo)")
                    st.info(
                        "VaaniShield synthetic/demo account control — freezing or unfreezing here updates "
                        "only this demo environment and does not affect any real bank account. "
                        "Permanent account closure is not supported."
                    )
                    acct_status = str(detail.get("status") or "ACTIVE").upper()
                    pending_sec_map = st.session_state.setdefault("account_security_pending", {})
                    sec_result_map = st.session_state.setdefault("account_security_results", {})
                    sec_busy_key = f"acct-sec-busy-{chosen_ref}"
                    if chosen_ref in sec_result_map:
                        prev_res = sec_result_map[chosen_ref]
                        if prev_res.get("kind") == "success":
                            st.success(prev_res.get("message"))
                        elif prev_res.get("kind") == "info":
                            st.info(prev_res.get("message"))
                        elif prev_res.get("kind") == "error":
                            st.error(prev_res.get("message"))

                    pending_sec = pending_sec_map.get(chosen_ref)
                    if pending_sec and pending_sec.get("status") == acct_status:
                        op_label = "Freeze" if pending_sec.get("operation") == "freeze_account" else "Unfreeze"
                        with st.container(border=True):
                            st.warning(pending_sec.get("message") or f"Confirm {op_label} for {chosen_ref}")
                            st.caption(f"Confirmation expires at: {pending_sec.get('expires_at')}")
                            c_ok, c_cancel = st.columns(2)
                            if c_ok.button(
                                f"Confirm {op_label}",
                                key=f"acct-sec-confirm-btn-{chosen_ref}",
                                type="primary",
                                disabled=bool(st.session_state.get(sec_busy_key)),
                            ):
                                st.session_state[sec_busy_key] = True
                                try:
                                    fn = (
                                        api.confirm_account_freeze
                                        if pending_sec.get("operation") == "freeze_account"
                                        else api.confirm_account_unfreeze
                                    )
                                    res = fn(chosen_ref, pending_sec["confirmation_id"], confirmed=True)
                                    pending_sec_map.pop(chosen_ref, None)
                                    sec_result_map[chosen_ref] = {
                                        "kind": "success",
                                        "message": res.get("message") or f"Account status is now {res.get('status')}.",
                                    }
                                    st.session_state[sec_busy_key] = False
                                    st.rerun()
                                except APIError as exc:
                                    pending_sec_map.pop(chosen_ref, None)
                                    sec_result_map[chosen_ref] = {"kind": "error", "message": str(exc)}
                                    st.session_state[sec_busy_key] = False
                                    st.rerun()
                            if c_cancel.button(
                                "Cancel Confirmation",
                                key=f"acct-sec-cancel-btn-{chosen_ref}",
                                disabled=bool(st.session_state.get(sec_busy_key)),
                            ):
                                st.session_state[sec_busy_key] = True
                                try:
                                    fn = (
                                        api.confirm_account_freeze
                                        if pending_sec.get("operation") == "freeze_account"
                                        else api.confirm_account_unfreeze
                                    )
                                    res = fn(chosen_ref, pending_sec["confirmation_id"], confirmed=False)
                                    pending_sec_map.pop(chosen_ref, None)
                                    sec_result_map[chosen_ref] = {
                                        "kind": "info",
                                        "message": res.get("message") or "Operation cancelled.",
                                    }
                                    st.session_state[sec_busy_key] = False
                                    st.rerun()
                                except APIError as exc:
                                    pending_sec_map.pop(chosen_ref, None)
                                    sec_result_map[chosen_ref] = {"kind": "error", "message": str(exc)}
                                    st.session_state[sec_busy_key] = False
                                    st.rerun()
                    else:
                        reason_val = st.text_input(
                            "Reason for freeze / unfreeze (min 5 characters)",
                            key=f"acct-sec-reason-{chosen_ref}",
                            placeholder="e.g., Suspicious activity review or customer verified",
                        )
                        action_label = "Request Freeze Confirmation" if acct_status == "ACTIVE" else "Request Unfreeze Confirmation"
                        if st.button(action_label, key=f"acct-sec-req-{chosen_ref}"):
                            try:
                                req_fn = api.request_account_freeze if acct_status == "ACTIVE" else api.request_account_unfreeze
                                proposal = req_fn(chosen_ref, reason_val)
                                pending_sec_map[chosen_ref] = proposal
                                sec_result_map.pop(chosen_ref, None)
                                st.rerun()
                            except APIError as exc:
                                st.error(str(exc))

                    with st.expander("Account Security Audit History", expanded=False):
                        sec_events = normalize_collection(api_call(api.get_account_security_audit, chosen_ref, 25))
                        if sec_events:
                            st.dataframe(pd.DataFrame(sec_events), width="stretch", hide_index=True)
                        else:
                            st.caption("No account security audit events recorded for this account yet.")

                st.markdown("#### Export Account Statement")
                st_c1, st_c2 = st.columns(2)
                stmt_start = st_c1.date_input("Statement from (optional)", value=None, key="stmt-start-date")
                stmt_end = st_c2.date_input("Statement to (optional)", value=None, key="stmt-end-date")
                if bool(stmt_start) != bool(stmt_end):
                    st.warning("Provide both start and end dates, or leave both blank for all dates.")
                elif stmt_start and stmt_end and stmt_start > stmt_end:
                    st.error("Statement start date cannot exceed end date.")
                else:
                    dl_c1, dl_c2 = st.columns(2)
                    try:
                        csv_bytes, csv_name, csv_mime = api.download_my_account_statement(
                            chosen_ref, start_date=stmt_start, end_date=stmt_end, fmt="csv"
                        )
                        dl_c1.download_button(
                            "Download CSV Statement",
                            data=csv_bytes,
                            file_name=csv_name,
                            mime=csv_mime,
                            key=f"dl-csv-{chosen_ref}",
                            width="stretch",
                        )
                    except APIError as exc:
                        dl_c1.error(str(exc))
                    try:
                        pdf_bytes, pdf_name, pdf_mime = api.download_my_account_statement(
                            chosen_ref, start_date=stmt_start, end_date=stmt_end, fmt="pdf"
                        )
                        dl_c2.download_button(
                            "Download PDF Statement",
                            data=pdf_bytes,
                            file_name=pdf_name,
                            mime=pdf_mime,
                            key=f"dl-pdf-{chosen_ref}",
                            width="stretch",
                        )
                    except APIError as exc:
                        dl_c2.error(str(exc))

                st.markdown("#### Account Transactions")
                acct_txs = normalize_collection(api_call(api.get_my_transactions, 25, chosen_ref))
                if acct_txs:
                    with st.container(key="accounts-tx-list"):
                        for tx in acct_txs:
                            st.markdown(
                                render_transaction_card_html(
                                    merchant=tx.get("merchant") or tx.get("description") or "Transaction",
                                    amount=tx.get("amount", 0),
                                    date_str=str(tx.get("transaction_date") or "")[:16],
                                    category=tx.get("category") or "General",
                                    status=tx.get("status") or "SUCCESS",
                                    tx_type=tx.get("transaction_type") or "DEBIT",
                                    ref_id=tx.get("reference_id"),
                                ),
                                unsafe_allow_html=True,
                            )
                    st.caption("Showing the latest 25 transactions. Use Transactions in the sidebar to search and filter.")
                else:
                    st.info("No transactions recorded for this account.")
        else:
            st.info("No accounts are available for this customer. Complete an application, request synthetic approval, then confirm account opening.")
            if st.button("Open a synthetic account", key="accounts-empty-open", type="primary"):
                request_navigation(st.session_state, "Account Opening Assistant", "Open New Account")
                st.rerun()
    
        st.write("")
    
        # Distinct sections for Account Linking & KYC Management
        k_col1, k_col2 = st.columns(2)
        with k_col1:
            with st.container(border=True):
                st.markdown("#### 🔗 Link External Bank Account")
                st.caption("MULTI-BANK ACCOUNT AGGREGATOR (RBI NBFC-AA)")
                st.markdown(
                    "Link accounts from other commercial banks (e.g. HDFC, ICICI, SBI) to view unified financial insights. "
                    "Account Aggregator consent integration is a planned capability."
                )
                st.info("Want to open an additional digital account within VaaniShield?")
                if st.button("➕ Open New VaaniShield Account", key="acc-mgmt-open-new-btn", width="stretch"):
                    request_navigation(st.session_state, "Account Opening Assistant", "Open New Account")
                    st.rerun()
    
        with k_col2:
            with st.container(border=True):
                st.markdown("#### 🛡️ Customer KYC Status")
                st.caption("ACCOUNT OPENING & DOCUMENT VERIFICATION")
                kyc_summary = fetch_kyc_status_summary(api)
                status_code = kyc_summary["status_code"]
                pill_class = (
                    "status-approved"
                    if status_code == "SUBMITTED"
                    else "status-pending"
                    if status_code in {"IN_PROGRESS", "PENDING_CONFIRMATION"}
                    else "status-blocked"
                )
                safe_badge = html.escape(kyc_summary["badge_label"])
                safe_headline = html.escape(kyc_summary["headline"])
                safe_details = html.escape(kyc_summary["details"])
                st.markdown(
                    f"• **Status**: <span class='acct-status-pill {pill_class}'>{safe_badge}</span><br>"
                    f"• **Verification Summary**: {safe_headline}<br>"
                    f"• **Details**: {safe_details}<br>"
                    f"• **KYC Documents Uploaded**: {kyc_summary['documents_uploaded']} of {kyc_summary['documents_required']}<br>"
                    "<small style='color:#8D91A9;'>Upload or review KYC documents in Account Opening Assistant &gt; KYC Documents.</small>",
                    unsafe_allow_html=True,
                )
                if kyc_summary.get("error"):
                    st.warning(kyc_summary["error"])

        st.write("")
        st.markdown("### Profile & Contact Management")
        profile_data = api_call(api.get_my_profile)
        if isinstance(profile_data, dict) and profile_data:
            with st.container(border=True):
                p_c1, p_c2, p_c3 = st.columns(3)
                p_c1.metric("Customer Name", str(profile_data.get("name") or "-"))
                p_c2.metric("Phone", str(profile_data.get("phone") or "Not set"))
                p_c3.metric("Email", str(profile_data.get("email") or "Not set"))
                addr_parts = [
                    profile_data.get("address_line_1"),
                    profile_data.get("address_line_2"),
                    profile_data.get("city"),
                    profile_data.get("state"),
                    profile_data.get("postal_code"),
                    profile_data.get("country"),
                ]
                addr_str = ", ".join(str(part) for part in addr_parts if part) or "No residential address recorded"
                st.caption(f"Residential Address: {addr_str}")
                if profile_data.get("verification_note"):
                    st.caption(profile_data["verification_note"])

            with st.form("profile_contact_update_form"):
                st.markdown("#### Update Contact & Residential Address")
                u1, u2 = st.columns(2)
                new_phone = u1.text_input("Phone number", value=str(profile_data.get("phone") or ""))
                new_email = u2.text_input("Email address", value=str(profile_data.get("email") or ""))
                a1, a2 = st.columns(2)
                addr1 = a1.text_input("Address line 1", value=str(profile_data.get("address_line_1") or ""))
                addr2 = a2.text_input("Address line 2 (optional)", value=str(profile_data.get("address_line_2") or ""))
                a3, a4, a5, a6 = st.columns(4)
                city_val = a3.text_input("City", value=str(profile_data.get("city") or ""))
                state_val = a4.text_input("State", value=str(profile_data.get("state") or ""))
                pin_val = a5.text_input("PIN / Postal Code", value=str(profile_data.get("postal_code") or ""))
                country_val = a6.text_input("Country", value=str(profile_data.get("country") or "India"))
                s1, s2 = st.columns(2)
                confirm_sensitive = s1.checkbox(
                    "I confirm these contact/profile changes",
                    value=False,
                    key="profile-confirm-checkbox",
                )
                stepup_pw = s2.text_input(
                    "Current password (optional step-up verification)",
                    type="password",
                    value="",
                )
                save_profile = st.form_submit_button("Save Profile Changes", width="stretch")

            if save_profile:
                patch_payload: dict = {"confirmed": bool(confirm_sensitive)}
                if new_phone.strip():
                    patch_payload["phone"] = new_phone.strip()
                if new_email.strip():
                    patch_payload["email"] = new_email.strip()
                if addr1.strip():
                    patch_payload["address_line_1"] = addr1.strip()
                if addr2.strip():
                    patch_payload["address_line_2"] = addr2.strip()
                if city_val.strip():
                    patch_payload["city"] = city_val.strip()
                if state_val.strip():
                    patch_payload["state"] = state_val.strip()
                if pin_val.strip():
                    patch_payload["postal_code"] = pin_val.strip()
                if country_val.strip():
                    patch_payload["country"] = country_val.strip()
                if stepup_pw:
                    patch_payload["current_password"] = stepup_pw
                try:
                    updated_prof = api.update_my_profile(patch_payload)
                    st.success(
                        f"Profile updated ({', '.join(updated_prof.get('changed_fields') or ['no changes'])}). "
                        f"Verification: {updated_prof.get('verification_method')}."
                    )
                except APIError as exc:
                    st.error(str(exc))

            audit_rows = normalize_collection(api_call(api.get_my_profile_audit, 10))
            if audit_rows:
                with st.expander("Recent Profile Change Audit Trail", expanded=False):
                    st.dataframe(pd.DataFrame(audit_rows), width="stretch", hide_index=True)
    
    elif page == "Transactions":
    
        st.markdown(
            '<div class="caption-muted">Search, filter, and audit your transaction ledger and multichannel risk indicators.</div>',
            unsafe_allow_html=True,
        )
    
        from frontend.components.transaction_explorer import render_transaction_explorer
        render_transaction_explorer(st, api, transactions or [], accounts=accounts)

    # --------------------------------------------------
    # FINANCIAL INTELLIGENCE PAGE
    # --------------------------------------------------
    
    elif page in {"Spending Analysis", "Category Analysis", "Merchant Analysis"}:
    
        if page == "Spending Analysis":
            from frontend.components.financial_views import build_spending_analysis_view_model

            vm = build_spending_analysis_view_model(summary, monthly_series=monthly_series)
            tot_cred = vm["total_credited"]
            tot_spent = vm["total_spent"]
            net_cf = vm["net_cash_flow"]
            sav_pct = vm["savings_ratio"]

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Total Income (Credits)", money(tot_cred))
            m2.metric("Total Expenditure (Debits)", money(tot_spent))
            m3.metric("Net Cash Flow", money(net_cf))
            m4.metric("Savings Ratio", f"{sav_pct:.1f}%", delta=f"{sav_pct:.1f}% saved")

            st.markdown("#### Monthly Income vs Expenditure Comparison")
            if vm["monthly_bar_rows"]:
                monthly_data = pd.DataFrame(vm["monthly_bar_rows"])
                fig_inc_exp = px.bar(
                    monthly_data,
                    x="Month",
                    y="Amount",
                    color="Type",
                    barmode="group",
                    color_discrete_map={"Income": "#4F46E5", "Expenditure": "#E11D48"},
                    text_auto=".2s",
                )
                fig_inc_exp.update_layout(
                    template="plotly_white",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#172033", family="sans-serif", size=12),
                    xaxis=dict(
                        title="Month",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    yaxis=dict(
                        title="Amount (₹)",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    legend=dict(
                        font=dict(color="#172033", size=12),
                        bgcolor="rgba(255,255,255,0.9)",
                        bordercolor="#E2E8F0",
                        borderwidth=1,
                        title_text="",
                    ),
                    margin=dict(l=20, r=20, t=30, b=20),
                )
                st.plotly_chart(fig_inc_exp, use_container_width=True)

                trend_df = pd.DataFrame(vm["trend_rows"])
                fig_trend = px.line(
                    trend_df,
                    x="Period",
                    y="Expenditure",
                    markers=True,
                    title=vm["trend_title"],
                    color_discrete_sequence=["#4F46E5"],
                )
                fig_trend.update_layout(
                    template="plotly_white",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#172033", family="sans-serif", size=12),
                    xaxis=dict(
                        title="Billing Period",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    yaxis=dict(
                        title="Total Debits (₹)",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    margin=dict(l=20, r=20, t=40, b=20),
                )
                st.plotly_chart(fig_trend, use_container_width=True)
            else:
                st.info("No recorded monthly transactions available for this account yet.")

            st.markdown("#### Financial Insights & Analysis")
            insights = financial.get("insights", [])
            if insights:
                for insight in insights:
                    st.info(insight.get("message", str(insight)) if isinstance(insight, dict) else str(insight))
            else:
                st.info(f"💡 {vm['fallback_insight']}")
    
        if page == "Category Analysis":
            if categories:
                cat_rows = []
                for c in categories:
                    name = c.get("category", "General")
                    amt = float(c.get("total_amount") or c.get("total_spent") or c.get("amount") or 0.0)
                    cnt = int(c.get("transaction_count") or c.get("count") or 1)
                    cat_rows.append({"Category": name, "Expenditure": amt, "Transactions": cnt})

                cat_df = pd.DataFrame(cat_rows).sort_values("Expenditure", ascending=False)
                tot_cat_spend = cat_df["Expenditure"].sum() or 1.0
                cat_df["% Contribution"] = (cat_df["Expenditure"] / tot_cat_spend * 100.0).round(1)

                top_cat = cat_df.iloc[0]
                safe_top_cat = html.escape(str(top_cat["Category"]))
                safe_top_cat_exp = html.escape(money(top_cat["Expenditure"]))
                safe_top_cat_pct = html.escape(str(top_cat["% Contribution"]))
                st.markdown(
                    textwrap.dedent(f"""
                    <div class="fin-callout">
                      🔥 <b>Highest Spending Category: {safe_top_cat}</b> — Total expenditure of <b>{safe_top_cat_exp}</b> 
                      accounting for <b>{safe_top_cat_pct}%</b> of all debits.
                    </div>
                    """).strip(),
                    unsafe_allow_html=True,
                )

                col_c1, col_c2 = st.columns([1.3, 1.2], gap="medium")
                with col_c1:
                    fig_cat = px.pie(
                        cat_df,
                        names="Category",
                        values="Expenditure",
                        hole=0.55,
                        title="Category Distribution",
                        color_discrete_sequence=px.colors.sequential.Purp,
                    )
                    fig_cat.update_layout(
                        template="plotly_white",
                        paper_bgcolor="rgba(0,0,0,0)",
                        plot_bgcolor="rgba(0,0,0,0)",
                        font=dict(color="#172033", family="sans-serif", size=12),
                        legend=dict(
                            font=dict(color="#172033", size=11),
                            bgcolor="rgba(255,255,255,0.9)",
                            bordercolor="#E2E8F0",
                            borderwidth=1,
                        ),
                        margin=dict(l=10, r=10, t=40, b=10),
                    )
                    st.plotly_chart(fig_cat, use_container_width=True)

                with col_c2:
                    st.markdown("##### Category Breakdown Table")
                    disp_df = cat_df.copy()
                    disp_df["Expenditure"] = disp_df["Expenditure"].apply(lambda x: money(x))
                    disp_df["% Contribution"] = disp_df["% Contribution"].apply(lambda x: f"{x}%")
                    st.dataframe(disp_df, use_container_width=True, hide_index=True)

                st.markdown("##### 💡 Category Insights")
                budget_recs = advisory.get("budget_recommendations") or {}
                rec_items = budget_recs.get("recommendations") if isinstance(budget_recs, dict) else []
                insight_lines = [
                    f"- **Top Category:** **{top_cat['Category']}** accounts for **{money(top_cat['Expenditure'])}** "
                    f"(**{top_cat['% Contribution']}%** of recorded category debits across {int(top_cat['Transactions'])} transactions)."
                ]
                if len(cat_df) > 1:
                    second_cat = cat_df.iloc[1]
                    insight_lines.append(
                        f"- **Second Largest Category:** **{second_cat['Category']}** accounts for **{money(second_cat['Expenditure'])}** "
                        f"(**{second_cat['% Contribution']}%**)."
                    )
                for rec in (rec_items or [])[:3]:
                    if isinstance(rec, dict) and rec.get("category") and rec.get("recommended_budget") is not None:
                        insight_lines.append(
                            f"- **Suggested Budget ({rec['category']}):** Target **{money(rec['recommended_budget'])}** "
                            f"(potential monthly saving: **{money(rec.get('potential_saving', 0))}**)."
                        )
                    elif isinstance(rec, str) and rec.strip():
                        insight_lines.append(f"- {rec.strip()}")
                st.markdown("\n".join(insight_lines))
            else:
                st.info("Category spending data is not available.")
    
        if page == "Merchant Analysis":
            if merchants:
                merch_rows = []
                for m in merchants:
                    name = m.get("merchant", "Merchant")
                    amt = float(m.get("total_spent") or m.get("total_amount") or m.get("amount") or 0.0)
                    cnt = int(m.get("transaction_count") or m.get("count") or 1)
                    merch_rows.append({"Merchant": name, "Total Spent": amt, "Transactions": cnt})

                merch_df = pd.DataFrame(merch_rows).sort_values("Total Spent", ascending=False)
                top_m = merch_df.iloc[0]
                safe_top_m = html.escape(str(top_m["Merchant"]))
                safe_top_m_spent = html.escape(money(top_m["Total Spent"]))
                safe_top_m_tx = html.escape(str(int(top_m["Transactions"])))

                st.markdown(
                    textwrap.dedent(f"""
                    <div class="fin-callout">
                      🏆 <b>Top Merchant by Spend: {safe_top_m}</b> — Total expenditure of <b>{safe_top_m_spent}</b> 
                      across <b>{safe_top_m_tx} transactions</b>.
                    </div>
                    """).strip(),
                    unsafe_allow_html=True,
                )

                col_m1, col_m2 = st.columns([1.4, 1.1], gap="medium")
                with col_m1:
                    fig_m = px.bar(
                        merch_df.head(8),
                        x="Total Spent",
                        y="Merchant",
                        orientation="h",
                        title="Top Merchants by Total Expenditure",
                        color="Total Spent",
                        color_continuous_scale="Viridis",
                        text_auto=".2s",
                    )
                    fig_m.update_layout(
                        template="plotly_white",
                        paper_bgcolor="rgba(0,0,0,0)",
                        plot_bgcolor="rgba(0,0,0,0)",
                        font=dict(color="#172033", family="sans-serif", size=12),
                        xaxis=dict(
                            title="Total Spent (₹)",
                            title_font=dict(color="#172033", size=12, weight="bold"),
                            tickfont=dict(color="#334155", size=11),
                            gridcolor="#E2E8F0",
                        ),
                        yaxis=dict(
                            title="Merchant",
                            title_font=dict(color="#172033", size=12, weight="bold"),
                            tickfont=dict(color="#334155", size=11),
                            autorange="reversed",
                        ),
                        margin=dict(l=10, r=10, t=40, b=10),
                    )
                    st.plotly_chart(fig_m, use_container_width=True)

                with col_m2:
                    st.markdown("##### Merchant Expenditure Details")
                    disp_m = merch_df.copy()
                    disp_m["Total Spent"] = disp_m["Total Spent"].apply(lambda x: money(x))
                    st.dataframe(disp_m, use_container_width=True, hide_index=True)
            else:
                st.info("Merchant spending data is not available.")
    
    
    # --------------------------------------------------
    # FINANCIAL ADVISOR SUBFEATURES
    # --------------------------------------------------
    
    elif page in {"Monthly Comparison", "Budgets & Recommendations"}:
    
        if page == "Monthly Comparison":
            from frontend.components.financial_views import build_monthly_comparison_view_model

            mc_vm = build_monthly_comparison_view_model(monthly_series=monthly_series)
            st.markdown(f"### {mc_vm['heading']}")
            st.caption(mc_vm["caption"])

            if not mc_vm["has_data"]:
                st.info("No recorded monthly transactions are available for comparison yet.")
            else:
                multi_month_df = pd.DataFrame(mc_vm["table_rows"])

                mc1, mc2, mc3 = st.columns(3)
                mc1.metric(
                    f"{mc_vm['latest_short']} Net Savings",
                    money(mc_vm["latest_net_savings"]),
                    delta=mc_vm["latest_net_delta"],
                    delta_color="normal",
                )
                mc2.metric(
                    f"{mc_vm['latest_short']} Expenditure",
                    money(mc_vm["latest_expenditure"]),
                    delta=mc_vm["latest_exp_delta"],
                    delta_color="inverse",
                )
                mc3.metric(
                    mc_vm["avg_label"],
                    money(mc_vm["avg_savings"]),
                    delta=mc_vm["avg_savings_rate_label"],
                )

                fig_multi = px.bar(
                    multi_month_df,
                    x="Month",
                    y=["Income", "Expenditure", "Net Savings"],
                    barmode="group",
                    title="Income, Expenditure & Net Savings Comparison",
                    color_discrete_map={"Income": "#4F46E5", "Expenditure": "#E11D48", "Net Savings": "#10B981"},
                )
                fig_multi.update_layout(
                    template="plotly_white",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#172033", family="sans-serif", size=12),
                    xaxis=dict(
                        title="Month",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    yaxis=dict(
                        title="Amount (₹)",
                        title_font=dict(color="#172033", size=13, weight="bold"),
                        tickfont=dict(color="#334155", size=11),
                        gridcolor="#E2E8F0",
                    ),
                    legend=dict(
                        font=dict(color="#172033", size=12),
                        bgcolor="rgba(255,255,255,0.9)",
                        bordercolor="#E2E8F0",
                        borderwidth=1,
                        title_text="",
                    ),
                    margin=dict(l=20, r=20, t=40, b=20),
                )
                st.plotly_chart(fig_multi, use_container_width=True)

                st.markdown("##### Historical Performance Ledger")
                disp_multi = multi_month_df.copy()
                for col in ["Income", "Expenditure", "Net Savings"]:
                    disp_multi[col] = disp_multi[col].apply(lambda x: money(x))
                st.dataframe(disp_multi, use_container_width=True, hide_index=True)

                safe_synthesis = html.escape(str(mc_vm.get("synthesis_text") or ""))
                st.markdown(
                    textwrap.dedent(f"""
                    <div class="fin-callout">
                      📊 <b>Month-over-Month Synthesis:</b> {safe_synthesis}
                    </div>
                    """).strip(),
                    unsafe_allow_html=True,
                )
        else:
            from frontend.components.financial_views import build_budget_allocation_view_model

            budget_vm = build_budget_allocation_view_model(advisory)

            st.markdown("### 50/30/20 Budget Allocation")
            b1, b2, b3 = st.columns(3)
            b1.metric("Needs (50% Target)", money(budget_vm["needs_spending"]), delta=budget_vm["needs_delta"])
            b2.metric("Wants (30% Target)", money(budget_vm["wants_spending"]), delta=budget_vm["wants_delta"])
            b3.metric("Savings (20% Target)", money(budget_vm["estimated_savings"]), delta=budget_vm["savings_delta"])

            unusual = advisory.get("unusual_spending", [])
            if unusual:
                st.markdown("##### ⚠️ Statistical Spending Alerts")
                st.dataframe(pd.DataFrame(unusual), use_container_width=True, hide_index=True)
                st.caption("These are statistical variance alerts for awareness, not confirmed fraudulent debits.")

            st.markdown("---")
            st.markdown("## 💡 Smart Savings & Investment Assistant")
            st.caption("Intelligent advisory tools: Fixed Deposits, Systematic Investment Plans (SIP), Synthetic IPO Tracker, and Tailored Recommendations.")

            synthetic_investment_notice = (
                '<div class="synthetic-disclosure-badge">'
                '⚖️ <b>Demo Disclosure:</b> Illustrative synthetic demo data. '
                'These are not live financial offers, investment recommendations or verified market listings.'
                '</div>'
            )
            st.markdown(synthetic_investment_notice, unsafe_allow_html=True)

            assistant_tab1, assistant_tab2, assistant_tab3, assistant_tab4 = st.tabs([
                "🏦 Fixed Deposit (FD) Hub",
                "📈 SIP Growth Calculator",
                "🚀 Upcoming IPO Tracker",
                "🎯 Tailored Savings Plan",
            ])

            with assistant_tab1:
                st.markdown("#### VaaniShield & Partner Fixed Deposit Plans")
                st.caption("Guaranteed returns with quarterly compound interest. Senior citizens receive +0.50% p.a.")

                fd_plans = [
                    {"Plan": "1-Year Prime FD", "Tenure": "12 Months", "Regular Rate": "7.10% p.a.", "Senior Rate": "7.60% p.a.", "Payout": "Quarterly Compounding"},
                    {"Plan": "3-Year Growth FD", "Tenure": "36 Months", "Regular Rate": "7.25% p.a.", "Senior Rate": "7.75% p.a.", "Payout": "Reinvestment / Maturity"},
                    {"Plan": "5-Year Tax Saver", "Tenure": "60 Months", "Regular Rate": "7.00% p.a.", "Senior Rate": "7.50% p.a.", "Payout": "Sec 80C Tax Exemption"},
                ]
                st.dataframe(pd.DataFrame(fd_plans), use_container_width=True, hide_index=True)

                st.markdown("##### 🧮 Interactive FD Maturity Calculator")
                fd_col1, fd_col2 = st.columns(2)
                with fd_col1:
                    fd_principal = st.number_input("Deposit Principal Amount (₹)", min_value=5000, max_value=5000000, value=50000, step=5000, key="fd_princ")
                    fd_tenure_years = st.selectbox("Investment Tenure", [1, 2, 3, 5], index=0, format_func=lambda x: f"{x} Year{'s' if x>1 else ''}", key="fd_ten")
                    is_senior = st.checkbox("Senior Citizen (+0.50% Extra)", value=False, key="fd_sen")

                base_rate = 7.10 if fd_tenure_years == 1 else (7.20 if fd_tenure_years == 2 else (7.25 if fd_tenure_years == 3 else 7.00))
                effective_rate = base_rate + (0.50 if is_senior else 0.0)
                r_dec = effective_rate / 100.0
                fd_maturity = fd_principal * ((1.0 + r_dec / 4.0) ** (4.0 * fd_tenure_years))
                fd_interest = fd_maturity - fd_principal

                with fd_col2:
                    st.markdown(
                        textwrap.dedent(f"""
                        <div class="fin-card" style="background:#F8FAFC;border:1px solid #E2E8F0;padding:1.4rem;">
                          <div style="font-size:0.75rem;font-weight:700;color:#64748B;text-transform:uppercase;">Estimated Maturity Value</div>
                          <div style="font:800 1.8rem 'Space Grotesk',sans-serif;color:#10B981;margin:0.25rem 0;">{money(fd_maturity)}</div>
                          <div style="font-size:0.88rem;color:#475569;margin-bottom:0.75rem;">Total Interest Earned: <b>{money(fd_interest)}</b></div>
                          <div style="font-size:0.8rem;color:#64748B;">Applied Interest Rate: <b>{effective_rate:.2f}% p.a.</b> (Quarterly compounding)</div>
                        </div>
                        """).strip(),
                        unsafe_allow_html=True,
                    )

            with assistant_tab2:
                st.markdown("#### Systematic Investment Plan (SIP) Wealth Builder")
                st.caption("Harness the power of rupee cost averaging and compounding for long-term equity growth.")

                sip_c1, sip_c2 = st.columns(2)
                with sip_c1:
                    monthly_sip = st.slider("Monthly SIP Contribution (₹)", min_value=1000, max_value=50000, value=10000, step=1000, key="sip_mo")
                    sip_years = st.slider("Investment Horizon (Years)", min_value=1, max_value=30, value=5, step=1, key="sip_yr")
                    sip_return_rate = st.slider("Expected Annual Return (%)", min_value=6.0, max_value=20.0, value=12.0, step=0.5, key="sip_ret")

                i_monthly = (sip_return_rate / 100.0) / 12.0
                n_months = sip_years * 12
                total_sip_invested = monthly_sip * n_months
                sip_future_value = monthly_sip * (((1.0 + i_monthly) ** n_months - 1.0) / i_monthly) * (1.0 + i_monthly)
                sip_wealth_gain = sip_future_value - total_sip_invested

                with sip_c2:
                    st.markdown(
                        textwrap.dedent(f"""
                        <div class="fin-card" style="background:#F8FAFC;border:1px solid #E2E8F0;padding:1.4rem;">
                          <div style="font-size:0.75rem;font-weight:700;color:#64748B;text-transform:uppercase;">Projected Corpus at Maturity</div>
                          <div style="font:800 1.8rem 'Space Grotesk',sans-serif;color:#4F46E5;margin:0.25rem 0;">{money(sip_future_value)}</div>
                          <div style="display:flex;justify-content:space-between;margin-top:0.75rem;border-top:1px solid #E2E8F0;padding-top:0.5rem;font-size:0.85rem;">
                            <span>Total Invested: <b>{money(total_sip_invested)}</b></span>
                            <span style="color:#059669;">Est. Returns: <b>+{money(sip_wealth_gain)}</b></span>
                          </div>
                        </div>
                        """).strip(),
                        unsafe_allow_html=True,
                    )

                sip_pie_df = pd.DataFrame([
                    {"Component": "Total Invested Capital", "Amount": total_sip_invested},
                    {"Component": "Estimated Wealth Growth", "Amount": sip_wealth_gain},
                ])
                fig_sip = px.pie(
                    sip_pie_df,
                    names="Component",
                    values="Amount",
                    hole=0.6,
                    title=f"Invested Capital vs Compounded Returns ({sip_years} Yrs)",
                    color_discrete_sequence=["#94A3B8", "#4F46E5"],
                )
                fig_sip.update_layout(
                    template="plotly_white",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#172033", family="sans-serif", size=12),
                    legend=dict(
                        font=dict(color="#172033", size=11),
                        bgcolor="rgba(255,255,255,0.9)",
                        bordercolor="#E2E8F0",
                        borderwidth=1,
                    ),
                    margin=dict(l=10, r=10, t=35, b=10),
                )
                st.plotly_chart(fig_sip, use_container_width=True)

                st.caption("⚠️ **Educational & Illustrative Disclaimer:** Mutual fund investments are subject to market risks. Please read all scheme-related documents carefully. Projections are calculated mathematically based on assumed compound annual growth rates and do not guarantee future returns.")

            with assistant_tab3:
                st.markdown("#### Synthetic Initial Public Offering (IPO) Watchlist")
                st.caption("Upcoming and active Indian stock market primary offerings (synthetic records).")

                ipo_data = pd.DataFrame([
                    {"Company": "TechFin Bharat Ltd", "Sector": "Fintech SaaS", "Price Band": "₹320 - ₹340", "Lot Size": "44 Shares", "Min Investment": "₹14,960", "Dates": "Nov 10 - Nov 12, 2026", "Status": "Upcoming"},
                    {"Company": "GreenEnergy Sol Pvt", "Sector": "Renewables", "Price Band": "₹185 - ₹195", "Lot Size": "75 Shares", "Min Investment": "₹14,625", "Dates": "Nov 14 - Nov 17, 2026", "Status": "Announced"},
                    {"Company": "HealthCare AI Diagnostics", "Sector": "Diagnostics", "Price Band": "₹510 - ₹535", "Lot Size": "28 Shares", "Min Investment": "₹14,980", "Dates": "Nov 18 - Nov 21, 2026", "Status": "Upcoming"},
                ])
                st.dataframe(ipo_data, use_container_width=True, hide_index=True)

                st.markdown(
                    textwrap.dedent("""
                    <div class="fin-callout">
                      ⚖️ <b>SEBI Regulatory & Risk Disclosure:</b> Equity investments and IPO applications are subject to market volatility. 
                      Retail investors should consult the Red Herring Prospectus (RHP) and evaluate risk tolerance before bidding.
                    </div>
                    """).strip(),
                    unsafe_allow_html=True,
                )

            with assistant_tab4:
                st.markdown(f"#### Personalized Financial Summary for {profile_name}")
                savings_analysis = advisory.get("savings_analysis") if isinstance(advisory, dict) else {}
                savings_analysis = savings_analysis if isinstance(savings_analysis, dict) else {}
                budget_block = advisory.get("budget_recommendations") if isinstance(advisory, dict) else {}
                budget_block = budget_block if isinstance(budget_block, dict) else {}
                rec_list = budget_block.get("recommendations") if isinstance(budget_block.get("recommendations"), list) else []

                monthly_income_val = savings_analysis.get("monthly_income")
                monthly_spend_val = savings_analysis.get("monthly_spending")
                est_savings_val = savings_analysis.get("estimated_savings")
                savings_rate_val = savings_analysis.get("savings_rate")

                plan_lines = []
                if monthly_spend_val is not None:
                    spend_f = float(monthly_spend_val)
                    reserve_low = spend_f * 6.0
                    reserve_high = spend_f * 10.0
                    plan_lines.append(
                        f"1. **Emergency Reserve Benchmark:** Based on recorded monthly spending of **{money(spend_f)}**, "
                        f"a 6–10 month liquidity target is **{money(reserve_low)} to {money(reserve_high)}**."
                    )
                else:
                    plan_lines.append(
                        "1. **Emergency Reserve Benchmark:** Monthly spending data is unavailable for this period."
                    )

                if monthly_income_val is not None and est_savings_val is not None:
                    rate_suffix = (
                        f" ({float(savings_rate_val):.1f}% savings rate)"
                        if savings_rate_val is not None
                        else ""
                    )
                    plan_lines.append(
                        f"2. **Monthly Savings Capacity:** Recorded monthly income is **{money(monthly_income_val)}** "
                        f"with estimated monthly savings of **{money(est_savings_val)}**{rate_suffix}."
                    )
                else:
                    plan_lines.append(
                        "2. **Monthly Savings Capacity:** Verified income or savings figures are currently unavailable."
                    )

                if rec_list:
                    formatted_recs = []
                    for rec in rec_list[:3]:
                        if isinstance(rec, dict) and rec.get("category") and rec.get("recommended_budget") is not None:
                            formatted_recs.append(
                                f"{rec['category']} target {money(rec['recommended_budget'])} "
                                f"(potential saving {money(rec.get('potential_saving', 0))})"
                            )
                        elif isinstance(rec, str) and rec.strip():
                            formatted_recs.append(rec.strip())
                    if formatted_recs:
                        plan_lines.append(
                            "3. **Category Budget Adjustments:** " + "; ".join(formatted_recs) + "."
                        )
                else:
                    plan_lines.append(
                        "3. **Category Budget Adjustments:** No specific overspending category adjustments were triggered for the selected period."
                    )

                credit_cards = [
                    c for c in cards if str(c.get("card_type", "")).upper() == "CREDIT"
                ]
                if credit_cards:
                    total_credit_lim = sum(float(c.get("credit_limit") or 0.0) for c in credit_cards)
                    total_credit_out = sum(float(c.get("outstanding_amount") or 0.0) for c in credit_cards)
                    if total_credit_lim > 0:
                        util_ratio = (total_credit_out / total_credit_lim) * 100.0
                        plan_lines.append(
                            f"4. **Credit Card Utilization:** Recorded credit card outstanding is **{money(total_credit_out)}** "
                            f"against a combined limit of **{money(total_credit_lim)}** (**{util_ratio:.1f}%** utilization)."
                        )
                    else:
                        plan_lines.append(
                            "4. **Credit Card Utilization:** Credit limit data is not available for active credit cards."
                        )
                else:
                    plan_lines.append(
                        "4. **Credit Card Utilization:** No credit cards are recorded on this profile."
                    )

                st.markdown("\n\n".join(plan_lines))
                st.caption("Derived strictly from your authenticated synthetic banking records for the active reporting period.")
    
    
    # --------------------------------------------------
    # CARDS AND LOANS SUBFEATURES
    # --------------------------------------------------
    
    elif page in {"Cards", "Loans"}:
    
        if page == "Cards":
            st.markdown("### Linked Debit & Credit Cards")
            st.caption("Select a card below to inspect limits, view financial details, or manage security controls.")
            if cards:
                _status_dot = {"ACTIVE": "🟢", "FROZEN": "🔵", "BLOCKED": "🔴"}
                card_labels = [
                    f"{_status_dot.get(str(c.get('status', 'ACTIVE')).upper(), '⚪')} •••• {c.get('last_four', '0000')} · "
                    f"{str(c.get('card_type', 'DEBIT')).title()}"
                    for c in cards
                ]
                card_tabs = st.tabs(card_labels)
                for idx, (tab, card) in enumerate(zip(card_tabs, cards)):
                    with tab:
                        card_ref = card.get("card_ref")
                        card_type = str(card.get("card_type", "DEBIT")).upper()
                        last4 = str(card.get("last_four", "0000"))
                        expiry = str(card.get("expiry_date") or "Not available")
                        status = str(card.get("status", "ACTIVE")).upper()
                        network = str(card.get("card_network") or "Card")
                        holder = str(card.get("cardholder_name") or profile_name)

                        raw_daily_lim = card.get("daily_limit")
                        raw_monthly_lim = card.get("monthly_limit")
                        daily_lim_label = money(float(raw_daily_lim)).replace(".00", "") if raw_daily_lim is not None else "Not configured"
                        monthly_lim_label = money(float(raw_monthly_lim)).replace(".00", "") if raw_monthly_lim is not None else "Not configured"
                        credit_lim = float(card.get("credit_limit") or 0.0)
                        avail_lim = float(card.get("available_credit_limit") or 0.0)
                        outstanding = float(card.get("outstanding_amount") or 0.0)
                        raw_acct_bal = card.get("account_balance")
                        if raw_acct_bal is not None:
                            acct_bal_label = money(float(raw_acct_bal)).replace(".00", "")
                        elif accounts:
                            acct_bal_label = money(sum(float(a.get("balance") or 0.0) for a in accounts))
                        else:
                            acct_bal_label = "Not available"

                        safe_card_type = html.escape(card_type)
                        safe_status = html.escape(status)
                        safe_status_cls = "".join(ch for ch in status.lower() if ch.isalnum() or ch in "-_") or "active"
                        safe_last4 = html.escape(last4)
                        safe_holder = html.escape(holder)
                        safe_expiry = html.escape(expiry)
                        safe_network = html.escape(network)

                        left_col, right_col = st.columns([1.2, 1.8], gap="medium")

                        with left_col:
                            if card_type == "CREDIT":
                                card_bg = "linear-gradient(135deg, #0F172A 0%, #1E293B 50%, #334155 100%)"
                                chip_bg = "linear-gradient(135deg, #F59E0B, #D97706)"
                                tag_color = "#94A3B8"
                            else:
                                card_bg = "linear-gradient(135deg, #0F172A 0%, #1E1B4B 45%, #4C0519 100%)"
                                chip_bg = "linear-gradient(135deg, #FBBF24, #F59E0B)"
                                tag_color = "#FBCFE8"

                            st.markdown(
                                textwrap.dedent(f"""
                                <div style="background:{card_bg};border:1px solid rgba(255,255,255,0.18);border-radius:16px;padding:1.25rem 1.4rem;box-shadow:0 8px 24px rgba(15,23,42,0.14);color:#fff;margin-bottom:1rem;box-sizing:border-box;max-width:100%;">
                                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.95rem;">
                                    <span style="font-size:0.75rem;font-weight:800;letter-spacing:1.2px;color:{tag_color};">VAANISHIELD {safe_card_type}</span>
                                    <span class="acct-status-pill status-{safe_status_cls}">{safe_status}</span>
                                  </div>
                                  <div style="display:flex;align-items:center;gap:10px;margin-bottom:0.85rem;">
                                    <div style="width:36px;height:26px;border-radius:5px;background:{chip_bg};border:1px solid rgba(255,255,255,0.3);"></div>
                                    <span style="font-size:0.8rem;color:rgba(255,255,255,0.8);">📡 Contactless</span>
                                  </div>
                                  <div style="font-family:'Space Grotesk',monospace;font-size:clamp(1.05rem, 1.4vw, 1.25rem);letter-spacing:2px;margin-bottom:0.95rem;color:#F8FAFC;word-break:break-word;">
                                    •••• •••• •••• {safe_last4}
                                  </div>
                                  <div style="display:flex;justify-content:space-between;align-items:flex-end;border-top:1px solid rgba(255,255,255,0.15);padding-top:0.65rem;">
                                    <div>
                                      <span style="font-size:0.58rem;color:{tag_color};letter-spacing:1px;display:block;">CARDHOLDER</span>
                                      <span style="font-size:0.84rem;font-weight:700;color:#FFFFFF;">{safe_holder}</span>
                                    </div>
                                    <div style="text-align:right;">
                                      <span style="font-size:0.58rem;color:{tag_color};letter-spacing:1px;display:block;">EXPIRES</span>
                                      <span style="font-size:0.84rem;font-weight:700;color:#FFFFFF;">{safe_expiry}</span>
                                    </div>
                                  </div>
                                  <div style="margin-top:0.65rem;text-align:right;font:700 0.98rem 'Space Grotesk',sans-serif;color:#FFFFFF;">
                                    {safe_network}
                                  </div>
                                </div>
                                """).strip(),
                                unsafe_allow_html=True,
                            )

                        with right_col:
                            st.markdown("#### Financial Limits & Balances")
                            if card_type == "CREDIT":
                                f1, f2, f3 = st.columns(3)
                                f1.metric("Credit Limit", money(credit_lim))
                                f2.metric("Available Credit", money(avail_lim))
                                f3.metric("Outstanding Due", money(outstanding), delta=f"{((outstanding/credit_lim)*100 if credit_lim else 0):.1f}% used", delta_color="inverse")

                                l1, l2 = st.columns(2)
                                l1.metric("Daily POS / ATM Limit", daily_lim_label)
                                l2.metric("Monthly Online Limit", monthly_lim_label)

                                util_pct = min(100.0, max(0.0, (outstanding / credit_lim * 100.0))) if credit_lim else 0.0
                                st.progress(util_pct / 100.0, text=f"Credit Utilization: {util_pct:.1f}% of limit used")
                            else:
                                f1, f2, f3 = st.columns(3)
                                f1.metric("Linked Account Balance", acct_bal_label)
                                f2.metric("Daily ATM / POS Limit", daily_lim_label)
                                f3.metric("Monthly Limit", monthly_lim_label)
                                st.info("💳 Debit card transactions are debited directly from your primary savings account.")

                            st.markdown("#### Security & Card Controls")
                            from frontend.components.card_operations import render_card_controls
                            render_card_controls(st, api, st.session_state, card)
                            from frontend.components.card_workflows import render_card_workflows
                            render_card_workflows(st, api, st.session_state, card)

                            with st.expander("⚙️ Card Limit Details"):
                                st.markdown(f"**Domestic ATM / POS Limit:** {daily_lim_label}")
                                st.markdown(f"**Monthly Online Limit:** {monthly_lim_label}")
                                st.caption(f"To change a limit, ask Vaani, e.g. \"set the daily limit on card {last4} to ₹30,000\".")
            else:
                st.info("No cards found.")
    
        if page == "Loans":
            st.markdown("### Loan Accounts & Liabilities")
            from frontend.components.loan_advisor import render_loan_advisor
            render_loan_advisor(st, api, loans or [])
            from frontend.components.loan_eligibility import render_loan_eligibility
            render_loan_eligibility(st, api)
            if loans:
                active_loans = [l for l in loans if str(l.get("status", "ACTIVE")).upper() == "ACTIVE"]
                closed_loans = [l for l in loans if str(l.get("status", "")).upper() == "CLOSED"]

                try:
                    portfolio_health = api.get_portfolio_loan_health()
                except Exception:
                    portfolio_health = None

                if isinstance(portfolio_health, dict):
                    overall_cls = portfolio_health.get("overall_classification", "INSUFFICIENT_DATA")
                    multi_ov = portfolio_health.get("multi_loan_overview") or {}
                    afford = portfolio_health.get("affordability_indicator") or {}
                    st.markdown("#### Loan Health Analysis")
                    if overall_cls == "HEALTHY":
                        st.success(f"Overall Loan Health: **{overall_cls}**")
                    elif overall_cls == "AT_RISK":
                        st.error(f"Overall Loan Health: **{overall_cls}**")
                    elif overall_cls == "ATTENTION_REQUIRED":
                        st.warning(f"Overall Loan Health: **{overall_cls}**")
                    else:
                        st.info(f"Overall Loan Health: **{overall_cls}**")

                    for reason_txt in portfolio_health.get("reasons") or []:
                        st.caption(reason_txt)
                    for warn_txt in portfolio_health.get("data_quality_warnings") or []:
                        st.warning(f"Data-quality warning: {warn_txt}")

                    col_h1, col_h2, col_h3, col_h4 = st.columns(4)
                    with col_h1:
                        st.metric("Total Outstanding Principal", money(float(multi_ov.get("total_outstanding_principal") or 0)))
                    with col_h2:
                        st.metric("Total Monthly EMI", money(float(multi_ov.get("total_monthly_emi_commitments") or 0)))
                    with col_h3:
                        st.metric("Principal Repaid (Actual)", money(float(multi_ov.get("total_principal_repaid") or 0)))
                    with col_h4:
                        st.metric("Interest Paid (Actual)", money(float(multi_ov.get("total_interest_paid") or 0)))

                    col_h5, col_h6, col_h7, col_h8 = st.columns(4)
                    with col_h5:
                        st.metric("Repayment Completion", f"{multi_ov.get('combined_repayment_completion_pct', '0.00')}%")
                    with col_h6:
                        st.metric("Projected Next 30 Days", money(float(multi_ov.get("total_projected_next_30_days") or 0)))
                    with col_h7:
                        st.metric("Projected Next 90 Days", money(float(multi_ov.get("total_projected_next_90_days") or 0)))
                    with col_h8:
                        st.metric("Overdue Amount", money(float(multi_ov.get("total_overdue_amount") or 0)))

                    ratio_pct = afford.get("emi_to_income_ratio_pct")
                    if ratio_pct is not None:
                        st.caption(f"EMI-to-Income Indicator: **{ratio_pct}%** ({afford.get('status')}) — {afford.get('disclaimer', '')}")
                    else:
                        st.caption(f"EMI-to-Income Indicator: **{afford.get('status', 'INSUFFICIENT_DATA')}** — {afford.get('disclaimer', '')}")

                    loan_items = portfolio_health.get("loans") or []
                    if loan_items:
                        with st.expander("Per-Loan Health Breakdown", expanded=False):
                            for item in loan_items:
                                ov = item.get("overview") or {}
                                prog = item.get("repayment_progress") or {}
                                intr = item.get("interest_burden") or {}
                                ob = item.get("upcoming_obligations") or {}
                                rel = item.get("repayment_reliability") or {}
                                hl = item.get("health") or {}
                                rem_int = intr.get("remaining_projected_interest")
                                rem_int_lbl = f"{money(float(rem_int))} (Projected)" if rem_int is not None else "Not available"
                                st.markdown(
                                    f"**{ov.get('loan_type', 'LOAN')} ({ov.get('loan_ref', '')}) — {hl.get('classification', 'INSUFFICIENT_DATA')}**"
                                )
                                st.caption(
                                    f"Completion: {prog.get('repayment_completion_pct', '0.00')}% · "
                                    f"Principal Repaid (Actual): {money(float(prog.get('principal_repaid') or 0))} · "
                                    f"Interest Paid (Actual): {money(float(prog.get('interest_paid') or 0))} · "
                                    f"Remaining Interest: {rem_int_lbl} · "
                                    f"Next 90d (Projected): {money(float(ob.get('next_90_days_obligation') or 0))}"
                                )
                                st.caption(f"Reliability: {rel.get('summary', '')}")
                                for r_msg in hl.get("reasons") or []:
                                    st.caption(f"• {r_msg}")

                try:
                    repayment_intel = api.get_portfolio_repayment_intelligence()
                except Exception:
                    repayment_intel = None

                if isinstance(repayment_intel, dict) and repayment_intel.get("monthly_emi_burden"):
                    st.markdown("#### Repayment Intelligence")
                    burden = repayment_intel.get("monthly_emi_burden") or {}
                    upcoming = repayment_intel.get("upcoming_obligations") or {}
                    conc = repayment_intel.get("repayment_concentration") or {}
                    overdue = repayment_intel.get("overdue_summary") or {}
                    rel = repayment_intel.get("repayment_reliability") or {}
                    cons = repayment_intel.get("historical_consistency") or {}
                    pressure = repayment_intel.get("financial_pressure") or {}
                    income_r = repayment_intel.get("income_ratios") or {}

                    p_level = pressure.get("pressure_level", "INSUFFICIENT_DATA")
                    if p_level in {"CRITICAL", "HIGH"}:
                        st.error(f"Financial Pressure: **{p_level}** — {' '.join(pressure.get('reasons') or [])}")
                    elif p_level in {"MODERATE", "INSUFFICIENT_DATA"}:
                        st.warning(f"Financial Pressure: **{p_level}** — {' '.join(pressure.get('reasons') or [])}")
                    else:
                        st.success(f"Financial Pressure: **{p_level}** — {' '.join(pressure.get('reasons') or [])}")

                    for w_msg in repayment_intel.get("data_quality_warnings") or []:
                        st.warning(f"Data-quality warning: {w_msg}")

                    col_r1, col_r2, col_r3, col_r4 = st.columns(4)
                    with col_r1:
                        emi_lbl = money(float(burden.get("total_monthly_emi") or 0))
                        st.metric("Monthly EMI Burden", f"{emi_lbl}{' (Est.)' if burden.get('is_estimate') else ''}")
                    with col_r2:
                        st.metric("Due 30 / 60 / 90 Days", f"{money(float(upcoming.get('due_30_days_amount') or 0))} / {money(float(upcoming.get('due_60_days_amount') or 0))} / {money(float(upcoming.get('due_90_days_amount') or 0))}")
                    with col_r3:
                        rate_val = rel.get("on_time_repayment_rate_pct")
                        st.metric("Verified On-Time Rate", f"{rate_val}%" if rate_val is not None else "INSUFFICIENT_DATA")
                    with col_r4:
                        st.metric("Concentration / Clusters", f"{conc.get('concentration_level', 'NONE')} ({conc.get('cluster_count', 0)})")

                    st.caption(
                        f"Consistency: **{cons.get('consistency_status', 'INSUFFICIENT_DATA')}** ({cons.get('summary', '')}) · "
                        f"Overdue: {overdue.get('overdue_installment_count', 0)} ({money(float(overdue.get('accumulated_overdue_amount') or 0))}) · "
                        f"Income Ratios: {income_r.get('status', 'INSUFFICIENT_DATA')}"
                    )

                    recs = repayment_intel.get("recommendations") or []
                    if recs:
                        with st.expander("Evidence-Based Repayment Recommendations", expanded=False):
                            for rec in recs:
                                st.markdown(f"**[{rec.get('priority', 'LOW')}] {rec.get('title', '')}** ({rec.get('based_on', 'VERIFIED_FACTS')})")
                                st.caption(rec.get("rationale", ""))
                            st.caption(repayment_intel.get("disclaimer", ""))

                if active_loans:
                    st.markdown("#### Active Loans")
                    for loan in active_loans:
                        loan_type = str(loan.get("loan_type") or "LOAN").upper()
                        raw_principal = loan.get("principal_amount")
                        raw_outstanding = loan.get("outstanding_amount")
                        raw_rate = loan.get("interest_rate")
                        raw_tenure = loan.get("tenure_months")
                        raw_remaining = loan.get("remaining_tenure_months")
                        raw_emi = loan.get("monthly_emi")
                        raw_next_emi = loan.get("next_emi_date")
                        status = str(loan.get("status") or "ACTIVE").upper()

                        principal_label = money(float(raw_principal)) if raw_principal is not None else "Not available"
                        outstanding_label = money(float(raw_outstanding)) if raw_outstanding is not None else "Not available"
                        rate_label = f"{raw_rate}% p.a." if raw_rate is not None else "Not available"
                        emi_label = money(float(raw_emi)) if raw_emi is not None else "EMI information unavailable"
                        next_emi = str(raw_next_emi) if raw_next_emi else "Repayment date not configured"

                        if raw_remaining is not None and raw_tenure is not None:
                            tenure_label = f"{raw_remaining} months remaining (of {raw_tenure} mos)"
                        elif raw_tenure is not None:
                            tenure_label = f"{raw_tenure} months (remaining tenure not available)"
                        elif raw_remaining is not None:
                            tenure_label = f"{raw_remaining} months remaining"
                        else:
                            tenure_label = "Not available"

                        if raw_principal is not None and raw_outstanding is not None and float(raw_principal) > 0:
                            principal_val = float(raw_principal)
                            outstanding_val = float(raw_outstanding)
                            repaid = max(principal_val - outstanding_val, 0.0)
                            pct_repaid = (repaid / principal_val * 100.0)
                            progress_title = f"Repayment Progress ({pct_repaid:.1f}% repaid)"
                            progress_detail = f"{money(repaid)} of {money(principal_val)}"
                        else:
                            pct_repaid = None
                            progress_title = "Repayment progress unavailable"
                            progress_detail = "Incomplete principal or balance data"

                        st.markdown(
                            textwrap.dedent(f"""
                            <div class="fintech-loan-card active-loan">
                              <div class="loan-card-header">
                                <div>
                                  <span class="loan-badge active">{html.escape(str(loan_type))} LOAN</span>
                                  <h3 class="loan-amount-primary">{html.escape(str(outstanding_label))} <small>Outstanding</small></h3>
                                </div>
                                <div class="loan-header-right">
                                  <span class="status-pill status-active">{html.escape(str(status))}</span>
                                  <div class="loan-emi-callout">
                                    <span class="emi-label">Monthly EMI</span>
                                    <span class="emi-val">{html.escape(str(emi_label))}</span>
                                  </div>
                                </div>
                              </div>
                              <div class="loan-details-grid">
                                <div class="loan-detail-item">
                                  <span class="detail-label">Original Principal</span>
                                  <span class="detail-val">{html.escape(str(principal_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Interest Rate</span>
                                  <span class="detail-val accent-teal">{html.escape(str(rate_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Tenure</span>
                                  <span class="detail-val">{html.escape(str(tenure_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Next EMI Due Date</span>
                                  <span class="detail-val accent-violet">{html.escape(str(next_emi))}</span>
                                </div>
                              </div>
                              <div class="loan-progress-wrap">
                                <div class="progress-labels">
                                  <span>{html.escape(str(progress_title))}</span>
                                  <span>{html.escape(str(progress_detail))}</span>
                                </div>
                              </div>
                            </div>
                            """).strip(),
                            unsafe_allow_html=True,
                        )
                        if pct_repaid is not None:
                            st.progress(min(max(pct_repaid / 100.0, 0.0), 1.0))

                        loan_ref = loan.get("loan_ref")
                        if loan_ref:
                            from frontend.components.loan_simulator import render_loan_simulator
                            render_loan_simulator(st, api, loan_ref)
                            with st.expander(f"View Repayment Schedule ({loan_type} · {loan_ref[-6:]})", expanded=False):
                                try:
                                    sched_state = api_call(api.get_loan_repayment_schedule, loan_ref)
                                except Exception as exc:
                                    st.error(f"Unable to load repayment schedule: {exc}")
                                    sched_state = None

                                if isinstance(sched_state, dict):
                                    if sched_state.get("has_schedule") and sched_state.get("schedule"):
                                        sched = sched_state["schedule"]
                                        st.caption(
                                            f"Projected Repayment Schedule (Unpaid Projections · Version {sched.get('schedule_version', 1)} · "
                                            f"Status: {sched.get('schedule_status', 'ACTIVE')}) — Confirmed repayments are recorded separately."
                                        )
                                        if sched.get("is_stale"):
                                            st.warning("Loan terms have changed since this schedule was generated.")
                                            if st.button("Regenerate Schedule", key=f"regen_sched_{loan_ref}"):
                                                try:
                                                    api_call(api.generate_loan_repayment_schedule, loan_ref, True)
                                                    st.rerun()
                                                except Exception as exc:
                                                    st.error(f"Could not regenerate schedule: {exc}")

                                        installments = sched.get("installments") or []
                                        unpaid = [i for i in installments if i.get("status") != "PAID"]
                                        next_inst = unpaid[0] if unpaid else None
                                        col_s1, col_s2, col_s3 = st.columns(3)
                                        with col_s1:
                                            st.metric(
                                                "Next EMI Breakdown",
                                                money(float(next_inst["emi_amount"])) if next_inst else "Not available",
                                                f"Principal {money(float(next_inst['principal_component']))} · Interest {money(float(next_inst['interest_component']))}" if next_inst else None,
                                            )
                                        with col_s2:
                                            st.metric(
                                                "Projected Total Interest",
                                                money(float(sched["total_interest_payable"])),
                                            )
                                        with col_s3:
                                            after_5 = unpaid[4]["closing_principal"] if len(unpaid) >= 5 else (unpaid[-1]["closing_principal"] if unpaid else "0.00")
                                            st.metric(
                                                "Remaining Principal (After 5 EMIs)",
                                                money(float(after_5)),
                                            )

                                        if unpaid:
                                            st.markdown("**Upcoming Projected Installments**")
                                            table_rows = [
                                                {
                                                    "No.": i["installment_number"],
                                                    "Due Date": i["due_date"],
                                                    "Opening Balance": money(float(i["opening_principal"])),
                                                    "EMI": money(float(i["emi_amount"])),
                                                    "Principal": money(float(i["principal_component"])),
                                                    "Interest": money(float(i["interest_component"])),
                                                    "Closing Balance": money(float(i["closing_principal"])),
                                                    "Status": f"{i['status']} (Projected)" if i.get("is_projected") else i["status"],
                                                }
                                                for i in unpaid[:12]
                                            ]
                                            st.dataframe(table_rows, use_container_width=True, hide_index=True)
                                        else:
                                            st.info("No upcoming unpaid installments.")

                                        # Phase 2B: Controlled EMI Payment Execution (Challenge -> Explicit Confirmation -> Atomic Execution)
                                        challenge_state_key = f"emi_challenge_{loan_ref}"
                                        result_state_key = f"emi_result_{loan_ref}"
                                        last_result = st.session_state.get(result_state_key)
                                        if isinstance(last_result, dict):
                                            if last_result.get("status") == "executed" and last_result.get("payment"):
                                                pay_info = last_result["payment"]
                                                st.success(
                                                    f"EMI #{pay_info.get('installment_number')} paid ({money(float(pay_info.get('amount', 0)))}) · "
                                                    f"Transaction Ref: {pay_info.get('transaction_ref')} · "
                                                    f"Updated Account Balance: {money(float(pay_info.get('account_balance_after') or 0))}"
                                                )
                                            elif last_result.get("status") == "declined":
                                                st.info("EMI payment cancelled. No deduction was made.")
                                            elif last_result.get("status") == "expired":
                                                st.warning("Previous payment confirmation expired. Please prepare a new confirmation.")
                                            elif last_result.get("error"):
                                                st.error(last_result["error"])

                                        eligible = [i for i in installments if i.get("status") in {"SCHEDULED", "OVERDUE"}]
                                        if eligible:
                                            st.markdown("**Pay Eligible EMI**")
                                            try:
                                                cust_accounts = api_call(api.get_my_accounts) or []
                                            except Exception:
                                                cust_accounts = []
                                            active_accounts = [
                                                a for a in cust_accounts
                                                if str(a.get("status") or "").upper() == "ACTIVE" and a.get("account_ref")
                                            ]
                                            if not active_accounts:
                                                st.warning("No active source account is available for EMI payment.")
                                            else:
                                                inst_labels = {
                                                    f"Installment #{i['installment_number']} · Due {i['due_date']} · {money(float(i['emi_amount']))} ({i['status']})": i
                                                    for i in eligible[:12]
                                                }
                                                acc_labels = {
                                                    f"{a.get('account_type', 'ACCOUNT')} {a.get('account_number', '')} · Balance {money(float(a.get('balance', 0)))}": a
                                                    for a in active_accounts
                                                }
                                                sel_inst_lbl = st.selectbox(
                                                    "Select Eligible Installment",
                                                    list(inst_labels.keys()),
                                                    key=f"emi_inst_sel_{loan_ref}",
                                                )
                                                sel_acc_lbl = st.selectbox(
                                                    "Select Source Account",
                                                    list(acc_labels.keys()),
                                                    key=f"emi_acc_sel_{loan_ref}",
                                                )
                                                sel_inst = inst_labels[sel_inst_lbl]
                                                sel_acc = acc_labels[sel_acc_lbl]

                                                if st.button("Review & Prepare EMI Payment", key=f"prep_emi_{loan_ref}"):
                                                    try:
                                                        challenge = api.create_loan_emi_payment_challenge(
                                                            loan_ref,
                                                            schedule_ref=sched.get("schedule_ref"),
                                                            repayment_ref=sel_inst["repayment_ref"],
                                                            account_ref=sel_acc["account_ref"],
                                                            amount=sel_inst["emi_amount"],
                                                        )
                                                        st.session_state[challenge_state_key] = challenge
                                                        st.session_state.pop(result_state_key, None)
                                                        st.rerun()
                                                    except Exception as exc:
                                                        st.session_state[result_state_key] = {"error": getattr(exc, "detail", str(exc))}
                                                        st.rerun()

                                                active_challenge = st.session_state.get(challenge_state_key)
                                                if isinstance(active_challenge, dict) and active_challenge.get("confirmation_id"):
                                                    with st.container(border=True):
                                                        st.markdown("**Explicit Payment Confirmation Required**")
                                                        st.write(
                                                            f"Installment **#{active_challenge['installment_number']}** (Due `{active_challenge['due_date']}`) · "
                                                            f"Exact EMI: **{money(float(active_challenge['emi_amount']))}**"
                                                        )
                                                        st.write(
                                                            f"Source: **{active_challenge['account_type']} {active_challenge['masked_account_number']}** · "
                                                            f"Balance Before: {money(float(active_challenge['account_balance_before']))} → "
                                                            f"After: **{money(float(active_challenge['projected_account_balance_after']))}**"
                                                        )
                                                        st.caption("Synthetic demo payment — no real funds are transferred.")
                                                        col_c1, col_c2 = st.columns(2)
                                                        conf_id = active_challenge["confirmation_id"]
                                                        if col_c1.button("Confirm & Pay EMI", key=f"conf_emi_{loan_ref}_{conf_id}", type="primary"):
                                                            try:
                                                                res = api.confirm_loan_emi_payment(
                                                                    loan_ref,
                                                                    confirmation_id=conf_id,
                                                                    confirmed=True,
                                                                    idempotency_key=f"ui-{conf_id}",
                                                                )
                                                                st.session_state[result_state_key] = res
                                                                st.session_state.pop(challenge_state_key, None)
                                                                st.rerun()
                                                            except Exception as exc:
                                                                st.session_state[result_state_key] = {"error": getattr(exc, "detail", str(exc))}
                                                                st.session_state.pop(challenge_state_key, None)
                                                                st.rerun()
                                                        if col_c2.button("Cancel", key=f"decl_emi_{loan_ref}_{conf_id}"):
                                                            try:
                                                                res = api.confirm_loan_emi_payment(
                                                                    loan_ref,
                                                                    confirmation_id=conf_id,
                                                                    confirmed=False,
                                                                )
                                                                st.session_state[result_state_key] = res
                                                                st.session_state.pop(challenge_state_key, None)
                                                                st.rerun()
                                                            except Exception as exc:
                                                                st.session_state[result_state_key] = {"error": getattr(exc, "detail", str(exc))}
                                                                st.session_state.pop(challenge_state_key, None)
                                                                st.rerun()

                                        # Verified Payment History derived strictly from persisted backend records
                                        try:
                                            pay_hist = api_call(api.get_loan_payment_history, loan_ref) or {}
                                        except Exception:
                                            pay_hist = {}
                                        hist_items = pay_hist.get("items") or []
                                        st.markdown("**Verified EMI Payment History**")
                                        if hist_items:
                                            st.dataframe(
                                                [
                                                    {
                                                        "No.": p["installment_number"],
                                                        "Due Date": p["due_date"],
                                                        "Amount": money(float(p["amount"])),
                                                        "Source": f"{p['account_type']} {p['masked_account_number']}",
                                                        "Transaction Ref": p["transaction_ref"],
                                                        "Payment Ref": p["payment_ref"],
                                                        "Paid At": str(p["created_at"])[:19],
                                                        "Status": p["status"],
                                                    }
                                                    for p in hist_items
                                                ],
                                                use_container_width=True,
                                                hide_index=True,
                                            )
                                        else:
                                            st.caption("No confirmed EMI payments recorded yet.")
                                    else:
                                        if sched_state.get("can_generate"):
                                            st.info("No persisted repayment schedule has been generated for this loan yet.")
                                            if st.button("Generate Repayment Schedule", key=f"gen_sched_{loan_ref}"):
                                                try:
                                                    api_call(api.generate_loan_repayment_schedule, loan_ref, False)
                                                    st.rerun()
                                                except Exception as exc:
                                                    st.error(f"Could not generate schedule: {exc}")
                                        else:
                                            st.warning(sched_state.get("unavailable_reason") or "Repayment schedule is unavailable for this loan.")

                if closed_loans:
                    st.write("")
                    st.markdown("#### Closed & Fully Repaid Loans")
                    for loan in closed_loans:
                        loan_type = str(loan.get("loan_type") or "LOAN").upper()
                        raw_principal = loan.get("principal_amount")
                        raw_outstanding = loan.get("outstanding_amount")
                        raw_rate = loan.get("interest_rate")
                        raw_tenure = loan.get("tenure_months")
                        raw_completion = loan.get("completion_date")

                        principal_label = money(float(raw_principal)) if raw_principal is not None else "Not available"
                        outstanding_label = money(float(raw_outstanding)) if raw_outstanding is not None else "Not available"
                        rate_label = f"{raw_rate}% p.a." if raw_rate is not None else "Not available"
                        tenure_label = f"{raw_tenure} months" if raw_tenure is not None else "Not available"
                        completion_date = str(raw_completion) if raw_completion else "Completion date not available"

                        st.markdown(
                            textwrap.dedent(f"""
                            <div class="fintech-loan-card closed-loan">
                              <div class="loan-card-header">
                                <div>
                                  <span class="loan-badge closed">{html.escape(str(loan_type))} LOAN</span>
                                  <h3 class="loan-amount-primary">{html.escape(str(outstanding_label))} <small>Fully Repaid & Closed</small></h3>
                                </div>
                                <div class="loan-header-right">
                                  <span class="status-pill status-closed">CLOSED</span>
                                </div>
                              </div>
                              <div class="loan-details-grid">
                                <div class="loan-detail-item">
                                  <span class="detail-label">Sanctioned Principal</span>
                                  <span class="detail-val">{html.escape(str(principal_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Historical Interest Rate</span>
                                  <span class="detail-val">{html.escape(str(rate_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Original Tenure</span>
                                  <span class="detail-val">{html.escape(str(tenure_label))}</span>
                                </div>
                                <div class="loan-detail-item">
                                  <span class="detail-label">Settlement / Completion Date</span>
                                  <span class="detail-val accent-emerald">{html.escape(str(completion_date))}</span>
                                </div>
                              </div>
                              <div class="loan-progress-wrap">
                                <div class="progress-labels">
                                  <span>Repayment Status: Fully Settled</span>
                                  <span>100% Repaid · No outstanding balance</span>
                                </div>
                              </div>
                            </div>
                            """).strip(),
                            unsafe_allow_html=True,
                        )
                        st.progress(1.0)
            else:
                st.info("No loans found.")
    
    
    # --------------------------------------------------
    # SECURITY CENTRE PAGE
    # --------------------------------------------------
    
    elif page == "Security Centre":
    
        st.markdown("## Security Centre")
    
        st.markdown(
            textwrap.dedent("""
            <div class="security-banner">
                🛡️ <b>VaaniShield Security Layer</b><br>
                Banking credentials and data protected by PBKDF2-SHA256 password cryptography and active audit logging.
            </div>
            """).strip(),
            unsafe_allow_html=True,
        )
    
        st.write("")
    
        # Security Activity & Login Audit Log
        st.markdown("### 🔐 Security Activity & Sign-In History")
        st.caption("Server-verified sign-in activity for your authenticated customer profile.")

        with st.spinner("Loading security activity..."):
            activity = load_security_activity_rows(api, limit=10)

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Recent Sign-In Events", activity["total"])
        m2.metric("Successful Logins", activity["success_count"])
        m3.metric("Failed Attempts", activity["failed_count"])
        active_cards_count = sum(1 for c in (cards or []) if str(c.get("status") or "").upper() == "ACTIVE")
        m4.metric("Active Linked Cards", active_cards_count)

        if activity["error"]:
            st.error(f"Unable to load security activity: {activity['error']}")
        elif activity["rows"]:
            formatted_rows = [
                {
                    **row,
                    "Outcome": "✅ SUCCESS" if row["Outcome"] == "SUCCESS" else "❌ FAILED",
                }
                for row in activity["rows"]
            ]
            audit_df = pd.DataFrame(formatted_rows)
            st.dataframe(audit_df, use_container_width=True, hide_index=True)
        else:
            st.info("No recent sign-in events recorded for your account yet.")

        st.markdown("### 💳 Card Security Overview")
        if cards:
            card_rows = [
                {
                    "Card": f"{c.get('card_network', 'Card')} {c.get('card_type', '')}".strip(),
                    "Ending In": f"•••• {c.get('last_four', '0000')}",
                    "Status": str(c.get("status", "UNKNOWN")).upper(),
                    "Expiry": str(c.get("expiry_date") or "—"),
                }
                for c in cards
            ]
            st.dataframe(pd.DataFrame(card_rows), use_container_width=True, hide_index=True)
        else:
            st.info("No cards found on this customer profile.")

        st.markdown("### Security Posture & Standards")
        sec_c1, sec_c2, sec_c3 = st.columns(3)
        with sec_c1:
            st.markdown(
                """
                <div class="fin-card">
                  <div style="font-size:0.75rem;font-weight:700;color:#64748B;">PASSWORD ENCRYPTION</div>
                  <div style="font:700 1.1rem 'Space Grotesk',sans-serif;color:#10B981;margin:0.25rem 0;">PBKDF2-SHA256</div>
                  <div style="font-size:0.8rem;color:#64748B;">100,000 hashing rounds with cryptographically secure random per-user salt.</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with sec_c2:
            st.markdown(
                """
                <div class="fin-card">
                  <div style="font-size:0.75rem;font-weight:700;color:#64748B;">SESSION INTEGRITY</div>
                  <div style="font:700 1.1rem 'Space Grotesk',sans-serif;color:#4F46E5;margin:0.25rem 0;">HMAC Signed Cookie</div>
                  <div style="font-size:0.8rem;color:#64748B;">HttpOnly, SameSite strict tamper-evident cryptographic session cookie.</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with sec_c3:
            st.markdown(
                """
                <div class="fin-card">
                  <div style="font-size:0.75rem;font-weight:700;color:#64748B;">FRAUD SHIELD</div>
                  <div style="font:700 1.1rem 'Space Grotesk',sans-serif;color:#059669;margin:0.25rem 0;">Active Monitoring</div>
                  <div style="font-size:0.8rem;color:#64748B;">Multi-channel scam detection & suspicious transaction intelligence active.</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        st.markdown("### Security Capabilities Roadmap")
        st.info("Scam detection: Multi-modal agent detection with message & voice call analysis is active.")
        st.info("Voice identity verification: Gnani Prisma V3 speech analysis active.")
        st.info("Fraud investigation: Dedicated security audit logs and ticket dispute system active.")
    

render_floating_assistant(st, api, st.session_state, in_dock=True)

st.divider()

st.caption(
    "VaaniShield 2.0 | AI-powered banking security | "
    "Synthetic demonstration environment"
)
