"""Native owner-only incident/replacement review controls; no direct database access."""
from uuid import uuid4

from frontend.api_client import APIError
from frontend.components.card_operations import _show_error

REASONS=("LOST","STOLEN","DAMAGED","EXPIRED")
LABELS={"submit_card_replacement":"Review replacement for confirmation",
    "cancel_card_replacement":"Request cancellation", "approve_card_replacement":"Prepare synthetic approval",
    "dispatch_card_replacement":"Prepare simulated dispatch", "deliver_card_replacement":"Prepare simulated delivery",
    "reject_card_replacement":"Prepare rejection"}


def _save_proposal(state,proposal):
    state.setdefault("pending_card_workflows",{})[proposal["card_ref"]]=proposal


def show_delivery_address(st,row):
    st.markdown("**Delivery address review**")
    address=row.get("delivery_address") or {}
    if not address:
        st.warning("A delivery address is required before submission.")
        return
    st.text("\n".join(str(address.get(key) or "") for key in ("address_line","city","state","postal_code")))
    st.caption("Customer-provided address; no government address verification or real delivery service is connected.")


def render_workflow_decision(st,api,state,card_ref,*,prefix="dashboard"):
    proposal=state.setdefault("pending_card_workflows",{}).get(card_ref)
    if not proposal:return
    with st.container(border=True,key=f"card-workflow-decision-{prefix}-{proposal['confirmation_id']}"):
        st.markdown("#### Explicit workflow confirmation")
        st.warning(proposal["message"])
        st.caption(f"Confirmation expires at {proposal['expires_at']}")
        address_confirmed=False
        if proposal.get("requires_address_confirmation"):
            try:
                row=api.get_card_replacement(proposal["replacement_ref"])
                show_delivery_address(st,row)
                address_confirmed=st.checkbox("I reviewed and confirm this delivery address.",
                    key=f"{prefix}-address-confirm-{proposal['confirmation_id']}")
            except APIError as exc:
                _show_error(st,state,exc)
                return
        yes,no=st.columns(2)
        confirmed=yes.button("Confirm workflow action",key=f"{prefix}-workflow-confirm-{proposal['confirmation_id']}",
            type="primary",disabled=proposal.get("requires_address_confirmation",False) and not address_confirmed)
        declined=no.button("Cancel this confirmation",key=f"{prefix}-workflow-decline-{proposal['confirmation_id']}")
        if confirmed or declined:
            try:
                with st.spinner("Applying your explicit workflow decision..."):
                    result=api.confirm_card_workflow(card_ref,proposal["confirmation_id"],proposal["operation"],
                        confirmed=confirmed,address_confirmed=address_confirmed)
                state["pending_card_workflows"].pop(card_ref,None)
                data=(result.get("action_result") or {}).get("data") or {}
                state["card_workflow_notice"]={"card_ref":card_ref,"message":data.get("message") or f"Confirmation {result['status']}. No workflow action was executed."}
                st.rerun()
            except APIError as exc:
                if exc.status_code in {404,409}:state["pending_card_workflows"].pop(card_ref,None)
                _show_error(st,state,exc)


def render_replacement(st,api,state,row,*,prefix,seen_keys=None):
    reference=row["replacement_ref"]
    if seen_keys is not None:
        if reference in seen_keys:return
        seen_keys.add(reference)
    with st.container(key=f"card-workflow-review-{prefix}-{reference}"):
        _render_replacement(st,api,state,row,prefix=prefix)


def _render_replacement(st,api,state,row,*,prefix):
    reference=row["replacement_ref"]
    st.markdown(f"**Replacement `{reference}` · {row['status']}**")
    st.caption(f"Reason: {row['reason']} · Original card: {row.get('original_card_status','See card status')} · Synthetic local workflow. Dispatch and delivery are simulated; no real postal tracking or card activation.")
    if row["status"] in {"DRAFT","PENDING_CONFIRMATION"}:
        show_delivery_address(st,row)
        with st.container(border=True):
            st.markdown("**Add or correct delivery address**")
            current=row.get("delivery_address") or {}
            with st.form(f"{prefix}-address-form-{reference}"):
                address={key:st.text_input(label,value=current.get(key) or "",key=f"{prefix}-{reference}-{key}")
                    for key,label in (("address_line","Delivery address"),("city","City"),("state","State"),("postal_code","Six-digit PIN code"))}
                save=st.form_submit_button("Save delivery address")
            if save:
                try:
                    with st.spinner("Saving the private delivery address..."):
                        api.update_card_delivery_address(reference,address)
                    state.setdefault("pending_card_workflows",{}).pop(row["card_ref"],None)
                    st.rerun()
                except APIError as exc:_show_error(st,state,exc)
    actions=row.get("allowed_actions") or []
    for operation in ("submit_card_replacement","cancel_card_replacement"):
        if operation in actions and st.button(LABELS[operation],key=f"{prefix}-{reference}-{operation}",
            disabled=operation=="submit_card_replacement" and row.get("needs_address",False)):
            try:
                _save_proposal(state,api.prepare_card_replacement(reference,operation))
                st.rerun()
            except APIError as exc:_show_error(st,state,exc)
    simulated=[op for op in actions if op not in {"submit_card_replacement","cancel_card_replacement"}]
    if simulated:
        with st.expander("Synthetic demo lifecycle controls"):
            st.caption("These explicit actions simulate local lifecycle progress. They do not contact a bank or courier.")
            for operation in simulated:
                if st.button(LABELS[operation],key=f"{prefix}-{reference}-{operation}"):
                    try:
                        _save_proposal(state,api.prepare_card_replacement(reference,operation))
                        st.rerun()
                    except APIError as exc:_show_error(st,state,exc)
    with st.container(border=True):
        st.markdown("**Replacement tracking timeline**")
        for event in row.get("events") or []:
            st.write(f"{event['occurred_at']} · {event['event_type'].replace('_',' ').title()} · {event.get('previous_state') or 'Start'} → {event['new_state']}")


def render_card_workflows(st,api,state,card):
    card_ref=card["card_ref"]
    notice=state.get("card_workflow_notice")
    if isinstance(notice,dict) and notice.get("card_ref")==card_ref:
        st.info(notice["message"])
        state.pop("card_workflow_notice",None)
    with st.expander("Report an incident or request a replacement"):
        st.caption("Lost/stolen reports require permanent blocking. Damaged reports do not automatically block a card.")
        category=st.selectbox("Incident / replacement reason",REASONS,key=f"workflow-reason-{card_ref}")
        left,right=st.columns(2)
        if left.button("Report card incident",key=f"workflow-incident-{card_ref}"):
            try:
                with st.spinner("Preparing the incident confirmation..."):
                    _save_proposal(state,api.propose_card_incident(card_ref,category))
                st.rerun()
            except APIError as exc:_show_error(st,state,exc)
        if right.button("Start replacement draft",key=f"workflow-replacement-{card_ref}"):
            try:
                with st.spinner("Saving the replacement draft..."):
                    api.create_card_replacement(card_ref,category,str(uuid4()))
                st.rerun()
            except APIError as exc:_show_error(st,state,exc)
        try:
            incidents=api.list_card_incidents(card_ref).get("items") or []
            rows=api.list_card_replacements(card_ref).get("items") or []
        except APIError as exc:
            _show_error(st,state,exc)
            return
        with st.container(border=True):
            st.markdown("**Incident history**")
            if not incidents:st.caption("No confirmed incident reports.")
            for incident in incidents:
                st.write(f"{incident['incident_ref']} · {incident['category']} · {incident['status']} · Original card: {incident['card_status']}")
                st.caption(incident["created_at"])
        for row in rows:
            render_replacement(st,api,state,row,prefix="dashboard")
        render_workflow_decision(st,api,state,card_ref)


def render_chat_replacement(st,api,state,workflow,*,prefix,seen_keys=None):
    try:
        row=api.get_card_replacement(workflow["replacement_ref"])
        if seen_keys is not None and row["replacement_ref"] in seen_keys:return
        render_replacement(st,api,state,row,prefix=prefix,seen_keys=seen_keys)
        render_workflow_decision(st,api,state,row["card_ref"],prefix=prefix)
    except APIError as exc:_show_error(st,state,exc)
