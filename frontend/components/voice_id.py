"""Voice ID setup: the customer reads three sentences so voice chat only answers them."""

from __future__ import annotations

import streamlit as st

from frontend.api_client import APIError


def _status(api, *, fresh: bool = False) -> dict | None:
    """Voice ID status, remembered for the session so the sidebar adds no request per click."""
    state = st.session_state
    if fresh or "voice_id_status" not in state:
        try:
            state["voice_id_status"] = api.get_voice_profile()
        except APIError:
            return None
    return state["voice_id_status"]


def voice_id_summary(api) -> str:
    status = _status(api)
    if not status or not status.get("available"):
        return "Voice ID is not available on this server."
    if status.get("enrolled"):
        return "On: voice chat only answers your voice."
    return "Off: voice chat answers anyone it hears."


@st.dialog("Teach Vaani my voice")
def voice_id_dialog(api) -> None:
    state = st.session_state
    status = _status(api, fresh=True)
    if not status or not status.get("available"):
        st.warning("Voice ID is not available on this server right now.")
        return
    required = int(status.get("required") or 3)
    samples = int(status.get("samples") or 0)
    sentences = status.get("sentences") or []

    if status.get("enrolled"):
        st.success("Your voice ID is saved. In voice chat Vaani ignores other people's voices.")
        st.caption("Vaani keeps a voice fingerprint of numbers, not your recordings.")
        col_add, col_remove = st.columns(2)
        if col_add.button("Record again", width="stretch", key="voice_id_restart"):
            try:
                api.delete_voice_profile()
            except APIError as exc:
                st.error(str(exc))
            else:
                state["voice_id_round"] = state.get("voice_id_round", 0) + 1
                st.rerun(scope="fragment")
        if col_remove.button("Remove voice ID", width="stretch", key="voice_id_remove"):
            try:
                api.delete_voice_profile()
            except APIError as exc:
                st.error(str(exc))
            else:
                state["voice_id_message"] = "Voice ID removed. Voice chat answers anyone it hears."
                st.rerun()
        return

    st.markdown(
        f"Read **{required} short sentences** in your normal voice, in a quiet place. "
        "After that, voice chat only answers you, not people talking nearby."
    )
    st.progress(samples / required, text=f"{samples} of {required} recorded")
    sentence = sentences[samples % len(sentences)] if sentences else "Hey Vaani, what is my balance?"
    st.markdown(f"#### “{sentence}”")
    round_key = f"voice_id_sample_{state.get('voice_id_round', 0)}_{samples}"
    recording = st.audio_input("Record this sentence", key=round_key, sample_rate=16000)
    if note := state.pop("voice_id_note", None):
        st.warning(note)
    if recording is not None:
        with st.spinner("Learning your voice…"):
            try:
                api.add_voice_sample(recording.getvalue())
            except APIError as exc:
                state["voice_id_note"] = str(exc)
                state["voice_id_round"] = state.get("voice_id_round", 0) + 1
            st.rerun(scope="fragment")
