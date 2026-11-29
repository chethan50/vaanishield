"""Small native Streamlit controls for server-confirmed synthetic card operations."""
from frontend.api_client import APIError
from frontend.session_state import sign_out


def _show_error(st, state, exc):
    if exc.status_code == 401:
        sign_out(state)
        st.rerun()
    st.error(str(exc))


def render_card_controls(st, api, state, card):
    ref = card.get("card_ref")
    status = card.get("status")
    pending = state.setdefault("pending_card_actions", {})
    notice = state.get("card_operation_notice")
    if isinstance(notice, dict) and notice.get("card_ref") == ref:
        st.success(notice["message"])
        state.pop("card_operation_notice", None)
    allowed = bool(ref and status in {"ACTIVE", "FROZEN"})
    if status == "BLOCKED":
        st.info("Permanently blocked. This card cannot be unfrozen or reactivated.")
        pending.pop(ref, None)
    elif not allowed:
        st.info("This card is unavailable for security operations. Refresh its status before proceeding.")
    left, right = st.columns(2)
    freeze = status != "FROZEN"
    operation = "freeze_card" if freeze else "unfreeze_card"
    if left.button("Freeze Card" if freeze else "Unfreeze Card", key=f"card-prepare-freeze-{ref}", disabled=not allowed, width="stretch"):
        try:
            proposal = api.request_card_freeze(ref, freeze=freeze)
            pending[ref] = {**proposal, "operation": operation}
            st.rerun()
        except APIError as exc:
            _show_error(st, state, exc)
    if right.button("Permanently Block Card", key=f"card-prepare-block-{ref}", disabled=not allowed, width="stretch"):
        try:
            proposal = api.request_card_block(ref)
            pending[ref] = {**proposal, "operation": "block_card"}
            st.rerun()
        except APIError as exc:
            _show_error(st, state, exc)
    proposal = pending.get(ref)
    if not proposal or not allowed:
        return
    with st.container(border=True):
        st.markdown("#### Confirm card operation")
        st.warning(proposal["message"])
        st.caption(f"Confirmation expires at {proposal['expires_at']}. Card status remains {status} until confirmed.")
        accept, decline = st.columns(2)
        confirm = accept.button("Confirm permanent block" if proposal["operation"] == "block_card" else "Confirm unfreeze" if proposal["operation"] == "unfreeze_card" else "Confirm freeze",
            key=f"card-confirm-{proposal['confirmation_id']}", type="primary", width="stretch")
        cancel = decline.button("Cancel", key=f"card-cancel-{proposal['confirmation_id']}", width="stretch")
        if confirm or cancel:
            try:
                if proposal["operation"] == "block_card":
                    result = api.confirm_card_block(ref, proposal["confirmation_id"], confirmed=confirm)
                else:
                    result = api.toggle_card_freeze(ref, freeze=proposal["operation"] == "freeze_card",
                        confirmed=confirm, confirmation_id=proposal["confirmation_id"])
                pending.pop(ref, None)
                state["card_operation_notice"] = {"card_ref": ref, "message": result["message"]}
                st.rerun()
            except APIError as exc:
                if exc.status_code in {404, 409}:
                    pending.pop(ref, None)
                _show_error(st, state, exc)


def render_chat_card_confirmation(st, api, state, pending, *, seen_keys=None):
    from frontend.components.conversation import support_confirmation_state
    if str(pending.get("conversation_id")) != str(state.get("conversation_id")):
        st.caption("Reopen this conversation to review its card proposal.")
        return
    confirmation_id = pending["confirmation_id"]
    key = f"card-action-{confirmation_id}"
    if seen_keys is not None:
        if key in seen_keys:
            return
        seen_keys.add(key)
    outcomes = state.setdefault("card_action_outcomes", {})
    outcome = outcomes.get(confirmation_id, {})
    status = support_confirmation_state(pending, outcome)
    if status != "pending":
        if status == "executed":
            data=((outcome.get("action_result") or {}).get("data") or {})
            st.success(data.get("message", "Confirmed card operation completed."))
            if data.get("incident_ref"):
                if pending["action"].get("incident_category")=="DAMAGED":
                    st.caption("Damage reporting did not block the card. You may use the existing temporary-freeze action if needed.")
                if st.button("Request a replacement",key=f"chat-replacement-offer-{confirmation_id}"):
                    try:
                        from uuid import uuid4
                        rows=api.list_card_replacements(pending["action"]["card_ref"])["items"]
                        row=next((r for r in rows if r["status"] not in {"DELIVERED","CANCELLED","REJECTED"}),None)
                        if row is None:
                            row=api.create_card_replacement(pending["action"]["card_ref"],pending["action"]["incident_category"],str(uuid4()))
                        outcome["replacement_ref"]=row["replacement_ref"]
                        st.rerun()
                    except APIError as exc:_show_error(st,state,exc)
            if outcome.get("replacement_ref"):
                from frontend.components.card_workflows import render_chat_replacement
                render_chat_replacement(st,api,state,{"replacement_ref":outcome["replacement_ref"]},
                    prefix=f"chat-offer-{confirmation_id}",seen_keys=seen_keys)
        else:
            st.info(f"Card confirmation {status}. Request a new proposal if needed.")
        return
    with st.container(border=True,key=f"card-workflow-confirmation-{confirmation_id}"):
        st.markdown("#### Card operation confirmation")
        st.warning(pending["summary"])
        address_confirmed=False
        if pending["action"]["action_type"]=="submit_card_replacement":
            try:
                row=api.get_card_replacement(pending["action"]["replacement_ref"])
                if row["version"] != pending["action"].get("replacement_version") or row["status"] != "PENDING_CONFIRMATION":
                    st.info("Replacement details changed. Prepare a new review before confirming.")
                    return
                from frontend.components.card_workflows import show_delivery_address
                show_delivery_address(st,row)
                address_confirmed=st.checkbox("I reviewed and confirm this delivery address.",key=f"chat-address-confirm-{confirmation_id}")
            except APIError as exc:
                _show_error(st,state,exc)
                return
        accept, decline = st.columns(2)
        confirm = accept.button("Confirm permanent block" if pending["action"]["action_type"] == "block_card" else "Confirm card action",
                                key=f"chat-card-confirm-{confirmation_id}", type="primary",
                                disabled=pending["action"]["action_type"]=="submit_card_replacement" and not address_confirmed)
        cancel = decline.button("Cancel", key=f"chat-card-cancel-{confirmation_id}")
        if confirm or cancel:
            try:
                result = api.confirm_assistant_action(confirmation_id, confirmed=confirm,
                    conversation_id=pending["conversation_id"], original_turn_id=pending["original_turn_id"],
                    action_type=pending["action"]["action_type"], card_ref=pending["action"]["card_ref"],
                    **({"address_confirmed":True} if address_confirmed else {}))
                outcomes[confirmation_id] = result
                st.rerun()
            except APIError as exc:
                _show_error(st, state, exc)
