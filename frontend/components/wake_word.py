"""Authenticated, panel-independent "Hey Vaani" wake-word host; pauses listening when the tab is hidden."""
from frontend.components.voice_composer import render_compact_voice


def render_wake_word_listener(st, state, api):
    from frontend.api_client import APIError
    from frontend.pages.assistant import LIVE_STATUS_SLOT_KEY, _api_error, _handle_voice_event, _load_history

    # Voice turns keep their own listening/thinking states; never reuse the chat's
    # status placeholder from a previous script run.
    state.pop(LIVE_STATUS_SLOT_KEY, None)
    with st.container(key="vaani-wake-host"):
        event = render_compact_voice(state)
    if isinstance(event, dict) and event.get("id") not in state.get("voice_component_processed_ids", set()):
        try:
            _load_history(api, state)
            _handle_voice_event(api, st, state, event)
        except APIError as exc:
            _api_error(st, state, exc)
