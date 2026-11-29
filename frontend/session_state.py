"""Streamlit session defaults for authenticated VaaniShield UI state."""

from datetime import datetime, timezone
from uuid import uuid4
import streamlit as st
from streamlit.errors import StreamlitWidgetAlreadyInstantiatedError

from frontend.api_client import APIError, VaaniShieldAPI

RESPONSE_LANGUAGE_OPTIONS_FULL = ["Automatic", "English", "Kannada", "Hindi"]
RESPONSE_LANGUAGE_OPTIONS_SHORT = ["Auto", "English", "Kannada", "Hindi"]
RESPONSE_MODE_LABELS = {
    "text": "Text",
    "speech": "Speech",
    "speech_and_text": "Speech + Text",
}
RESPONSE_MODE_CODES = {label: code for code, label in RESPONSE_MODE_LABELS.items()}

CODE_TO_FULL_LABEL = {
    None: "Automatic",
    "en-IN": "English",
    "kn-IN": "Kannada",
    "hi-IN": "Hindi",
}

FULL_LABEL_TO_CODE = {
    "Automatic": None,
    "English": "en-IN",
    "Kannada": "kn-IN",
    "Hindi": "hi-IN",
}

CODE_TO_SHORT_LABEL = {
    None: "Auto",
    "en-IN": "English",
    "kn-IN": "Kannada",
    "hi-IN": "Hindi",
}

SHORT_LABEL_TO_CODE = {
    "Auto": None,
    "English": "en-IN",
    "Kannada": "kn-IN",
    "Hindi": "hi-IN",
}


DEFAULTS = {
    "authenticated": False,
    "customer": None,
    "main_feature": "Banking Information",
    "assistant_open": False,
    "assistant_conversations": [],
    "subfeature_banking_information": "Overview",
    "subfeature_financial_intelligence": "Spending Analysis",
    "subfeature_scam_detection": "Message Analysis",
    "subfeature_customer_support": "Ask Support Assistant",
    "subfeature_account_opening_assistant": "Open New Account",
    "nav_history": [],
    "conversation_id": None,
    "conversation_messages": [],
    "loaded_conversation_id": None,
    "conversation_cursor": None,
    "conversation_has_more": False,
    "conversation_list": [],
    "conversation_list_cursor": None,
    "conversation_list_has_more": False,
    "last_audio_hash": None,
    "audio_widget_epoch": 0,
    "audio_cache": {},
    "audio_playback_visible": {},
    "response_mode": "text",
    "response_mode_explicit": False,
    "dock_response_mode_selector": "Text",
    "assistant_response_mode": "Text",
    "composer_menu_epoch": 0,
    "language_hint": "auto",
    "language_display": "Automatic",
    "response_language": None,
    "sidebar_assistant_language": "Automatic",
    "dock_copilot_language_selector": "Auto",
    "response_language_display": "Automatic",
    "session_validated_at": None,
    "last_api_error": None,
    "pending_card_block": {},
    "pending_card_actions": {},
    "pending_card_workflows": {},
    "card_workflow_notice": None,
    "card_action_outcomes": {},
    "card_operation_notice": None,
    "assistant_retry_payload": None,
    "assistant_failed_turn": None,
    "pending_scam_assessment_id": None,
    "pending_scam_conversation_id": None,
    "latest_scam_assessment": None,
    "scam_audio_epoch": 0,
    "last_scam_audio_hash": None,
    "support_action_outcomes": {},
    "support_selected_ticket_ref": None,
    "support_ticket_filters": {"status": "All statuses", "category": "All categories"},
    "support_ticket_items": None,
    "support_ticket_cursor": None,
    "support_ticket_has_more": False,
    "support_ticket_filter_key": None,
    "support_ticket_cache_customer_key": None,
    "transaction_risk_customer_key": None,
    "transaction_risk_transactions": None,
    "transaction_risk_tx_page": 0,
    "transaction_risk_selected_ref": None,
    "transaction_risk_latest_result": None,
    "transaction_risk_transactions_error": None,
    "transaction_risk_history_items": None,
    "transaction_risk_history_cursor": None,
    "transaction_risk_history_has_more": False,
    "transaction_risk_history_error": None,
    "transaction_risk_detail": None,
    "transaction_risk_detail_id": None,
    "transaction_risk_detail_error": None,
    "transaction_risk_follow_up_assessment_id": None,
    "transaction_risk_follow_up_conversation_id": None,
    "investigation_customer_key": None,
    "investigation_items": None,
    "investigation_cursor": None,
    "investigation_has_more": False,
    "investigation_error": None,
    "investigation_detail": None,
    "investigation_detail_ref": None,
    "investigation_action_outcomes": {},
    "investigation_filter_key": None,
    "investigation_status_filter": "All statuses",
    "investigation_category_filter": "All categories",
    "investigation_search": "",
    "investigation_evidence_items": None,
    "investigation_transaction_evidence_items": None,
    "account_application_step": None,
    "account_application_cache": None,
    "account_application_selected_ref": None,
    "account_application_last_submitted": None,
    "account_application_timeline_ref": None,
    "account_application_cancel_ref": None,
    "account_application_cancel_prep": None,
    "account_application_dev_otp": None,
    "account_application_include_archived": False,
    "pending_navigation": None,
    "wake_word_enabled": False,
    "wake_word_auto_enabled": True,
    "wake_pref_epoch": 0,
    "wake_recognition_mode": "on_device",
    "wake_browser_consent": False,
    "voice_component_response": None,
    "voice_component_event_id": None,
    "wake_activated": False,
}


def initialize_session_state(state, api_factory=VaaniShieldAPI):
    # Expiry handlers can sign out after widgets have rendered. Apply their
    # preference reset at the start of the next run, before creating widgets.
    if state.pop("_reset_wake_preference", False):
        state["wake_word_auto_enabled"] = DEFAULTS["wake_word_auto_enabled"]
    if "api_client" not in state:
        state["api_client"] = api_factory()
    for key, value in DEFAULTS.items():
        if key not in state:
            state[key] = value.copy() if isinstance(value, (dict, list)) else value

    # Ensure widget selector keys align with canonical response_language
    if state.get("response_mode") not in RESPONSE_MODE_LABELS:
        state["response_mode"] = "text"
    expected_mode = RESPONSE_MODE_LABELS[state["response_mode"]]
    if state.get("dock_response_mode_selector") not in RESPONSE_MODE_CODES:
        state["dock_response_mode_selector"] = expected_mode
    if state.get("assistant_response_mode") not in RESPONSE_MODE_CODES:
        state["assistant_response_mode"] = expected_mode

    canon = state.get("response_language")
    if canon in CODE_TO_FULL_LABEL:
        expected_full = CODE_TO_FULL_LABEL[canon]
        expected_short = CODE_TO_SHORT_LABEL[canon]
        if "sidebar_assistant_language" not in state or state.get("sidebar_assistant_language") not in RESPONSE_LANGUAGE_OPTIONS_FULL:
            state["sidebar_assistant_language"] = expected_full
        if "dock_copilot_language_selector" not in state or state.get("dock_copilot_language_selector") not in RESPONSE_LANGUAGE_OPTIONS_SHORT:
            state["dock_copilot_language_selector"] = expected_short
        if "response_language_display" not in state or state.get("response_language_display") not in RESPONSE_LANGUAGE_OPTIONS_FULL:
            state["response_language_display"] = expected_full


def clear_pending_scam_assessment(state):
    state["pending_scam_assessment_id"] = None
    state["pending_scam_conversation_id"] = None


def clear_support_ticket_cache(state):
    state["support_selected_ticket_ref"] = None
    state["support_ticket_items"] = None
    state["support_ticket_cursor"] = None
    state["support_ticket_has_more"] = False
    state["support_ticket_filter_key"] = None
    state["support_ticket_cache_customer_key"] = None


def clear_transaction_risk_cache(state):
    """Drop customer-scoped transaction data and pending assistant handoff state."""
    for key, value in DEFAULTS.items():
        if key.startswith("transaction_risk_"):
            state[key] = value.copy() if isinstance(value, (dict, list)) else value


def clear_investigation_cache(state):
    for key, value in DEFAULTS.items():
        if key.startswith("investigation_"):
            state[key] = value.copy() if isinstance(value, (dict, list)) else value


def clear_account_application_cache(state):
    for key, value in DEFAULTS.items():
        if key.startswith("account_application_"):
            state[key] = value.copy() if isinstance(value, (dict, list)) else value
    state["pending_navigation"] = None


def bind_pending_scam_assessment(state, assessment_id, conversation_id):
    state["pending_scam_assessment_id"] = str(assessment_id) if assessment_id else None
    state["pending_scam_conversation_id"] = str(conversation_id) if assessment_id and conversation_id else None


def reset_conversation_state(state):
    for key in list(state):
        if key.startswith(("kyc_chat_", "chat_application_", "account_chat_", "account_review_for_", "voice_component_", "active_voice_component_")):
            if key in {"voice_component_processed_ids", "voice_component_event_id"}:
                continue
            state.pop(key, None)
    state.pop("voice_retry_audio", None)
    state["conversation_id"] = None
    state["conversation_messages"] = []
    state["loaded_conversation_id"] = None
    state["conversation_cursor"] = None
    state["conversation_has_more"] = False
    state["audio_cache"] = {}
    state["audio_playback_visible"] = {}
    state["assistant_retry_payload"] = None
    state["assistant_failed_turn"] = None
    state["support_action_outcomes"] = {}
    clear_pending_scam_assessment(state)
    state["investigation_action_outcomes"] = {}


def sign_out(state, api_factory=VaaniShieldAPI):
    """Clear local identity immediately; defer widget assignments until initialization."""
    old_client = state.get("api_client")
    if old_client:
        old_client.close()
    state["api_client"] = api_factory()
    state["authenticated"] = False
    state["assistant_open"] = False
    state["assistant_conversations"] = []
    state["pending_attachments"] = []
    state.pop("uploaded_attachment_hashes", None)
    state.pop("autoplay_audio_id", None)
    state.pop("last_audio_submission_key", None)
    state["assistant_submission_in_progress"] = False
    state["pending_card_block"] = {}
    state["pending_card_actions"] = {}
    state["pending_card_workflows"] = {}
    state["card_workflow_notice"] = None
    state["card_action_outcomes"] = {}
    state["card_operation_notice"] = None
    state["last_api_error"] = None
    state["last_audio_hash"] = None
    state.pop("voice_session_scope", None)
    state["customer"] = None
    state["session_validated_at"] = None
    state["latest_scam_assessment"] = None
    state["last_scam_audio_hash"] = None
    state["conversation_list"] = []
    state["conversation_list_cursor"] = None
    state["conversation_list_has_more"] = False
    reset_conversation_state(state)
    state.pop("voice_component_processed_ids", None)
    state.pop("voice_component_event_id", None)
    state.pop("voice_diagnostics", None)
    state["_reset_wake_preference"] = True
    state["wake_pref_epoch"] = 0
    state["wake_word_enabled"] = False
    state["wake_activated"] = False
    for key in ("login_email", "signin_email_field", "signin_password_field", "sign_out_error"):
        state.pop(key, None)
    # Do not repopulate a signed-out password from the demo environment default.
    state["login_password"] = ""
    clear_support_ticket_cache(state)
    clear_transaction_risk_cache(state)
    clear_investigation_cache(state)
    clear_account_application_cache(state)


def on_sign_out():
    """Revoke using the authenticated client before replacing it and clearing state.

    Used as a button callback so cleanup runs before this run's widgets exist.
    Retain the client on API failure so the user can retry server revocation.
    """
    state = st.session_state
    try:
        state["api_client"].delete_demo_session()
    except APIError:
        state["sign_out_error"] = "Sign out could not be completed. Please try again."
        return
    sign_out(state)
    state["sign_out_notice"] = "You have been signed out securely."


def mark_session_valid(state, customer):
    previous = state.get("customer") or {}
    if previous.get("customer_key") != customer.get("customer_key"):
        clear_support_ticket_cache(state)
        clear_transaction_risk_cache(state)
        clear_investigation_cache(state)
        clear_account_application_cache(state)
        reset_conversation_state(state)
    if not state.get("authenticated") or previous.get("customer_key") != customer.get("customer_key"):
        state["assistant_open"] = False
        state["main_feature"] = "Banking Information"
        state["voice_session_scope"] = str(uuid4())
        state["wake_word_auto_enabled"] = True
        state["wake_pref_epoch"] = 0
    state["authenticated"] = True
    state["customer"] = customer
    state["session_validated_at"] = datetime.now(timezone.utc)


def session_validation_due(state, max_age_seconds=120):
    validated = state.get("session_validated_at")
    if not validated:
        return True
    age = (datetime.now(timezone.utc) - validated).total_seconds()
    return age >= max_age_seconds


def on_sidebar_language_change():
    """Callback triggered by Streamlit when the sidebar response language changes."""
    selected = st.session_state.get("sidebar_assistant_language", "Automatic")
    code = FULL_LABEL_TO_CODE.get(selected)
    st.session_state["response_language"] = code
    dock_label = CODE_TO_SHORT_LABEL.get(code, "Auto")
    try:
        st.session_state["dock_copilot_language_selector"] = dock_label
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass
    try:
        st.session_state["response_language_display"] = selected
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass


def on_dock_language_change():
    """Callback triggered by Streamlit when the dock copilot response language changes."""
    selected = st.session_state.get("dock_copilot_language_selector", "Auto")
    code = SHORT_LABEL_TO_CODE.get(selected)
    st.session_state["response_language"] = code
    full_label = CODE_TO_FULL_LABEL.get(code, "Automatic")
    try:
        st.session_state["sidebar_assistant_language"] = full_label
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass
    try:
        st.session_state["response_language_display"] = full_label
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass


def on_composer_language_change():
    """Callback triggered by Streamlit when the voice composer response language changes."""
    selected = st.session_state.get("response_language_display", "Automatic")
    code = FULL_LABEL_TO_CODE.get(selected)
    st.session_state["response_language"] = code
    full_label = CODE_TO_FULL_LABEL.get(code, "Automatic")
    dock_label = CODE_TO_SHORT_LABEL.get(code, "Auto")
    try:
        st.session_state["sidebar_assistant_language"] = full_label
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass
    try:
        st.session_state["dock_copilot_language_selector"] = dock_label
    except (StreamlitWidgetAlreadyInstantiatedError, Exception):
        pass


def sync_response_language(state, language_code: str | None):
    """Keep response language and its UI widget selectboxes synchronized across feature views.

    Updates the canonical `response_language` state and safely propagates
    corresponding labels to widget-backed keys. Catches StreamlitWidgetAlreadyInstantiatedError
    to ensure calling this function never crashes the Streamlit execution lifecycle.
    """
    state["response_language"] = language_code
    dock_label = CODE_TO_SHORT_LABEL.get(language_code, "Auto")
    full_label = CODE_TO_FULL_LABEL.get(language_code, "Automatic")
    for key, val in (
        ("sidebar_assistant_language", full_label),
        ("dock_copilot_language_selector", dock_label),
        ("response_language_display", full_label),
    ):
        try:
            state[key] = val
        except (StreamlitWidgetAlreadyInstantiatedError, Exception) as exc:
            # StreamlitWidgetAlreadyInstantiatedError cannot be reassigned once instantiated.
            # Catching here protects against mid-run programmatic mutations.
            if isinstance(exc, StreamlitWidgetAlreadyInstantiatedError) or "cannot be modified after the widget with that key is instantiated" in str(exc):
                pass
            else:
                raise


def _sync_response_mode(selected, source_key):
    code = RESPONSE_MODE_CODES.get(selected, "text")
    st.session_state["response_mode"] = code
    st.session_state["response_mode_explicit"] = True
    for key in ("dock_response_mode_selector", "assistant_response_mode"):
        if key == source_key:
            continue
        try:
            st.session_state[key] = RESPONSE_MODE_LABELS[code]
        except StreamlitWidgetAlreadyInstantiatedError:
            pass


def on_dock_response_mode_change():
    _sync_response_mode(
        st.session_state.get("dock_response_mode_selector", "Text"),
        "dock_response_mode_selector",
    )


def on_assistant_response_mode_change():
    _sync_response_mode(
        st.session_state.get("assistant_response_mode", "Text"),
        "assistant_response_mode",
    )


def on_wake_preference_change():
    """Increment preference epoch when the user toggles automatic wake-word listening."""
    st.session_state["wake_pref_epoch"] = int(st.session_state.get("wake_pref_epoch", 0)) + 1



def part_of_day(now=None) -> str:
    """'morning', 'afternoon' or 'evening' in IST. Late hours stay 'evening' (never 'night')."""
    from datetime import datetime, timedelta, timezone

    hour = (now or datetime.now(timezone(timedelta(hours=5, minutes=30)))).hour
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    return "evening"


def first_name(display_name) -> str:
    parts = [p for p in str(display_name or "").split() if p]
    return parts[0] if parts else "there"
