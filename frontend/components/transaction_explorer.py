"""The existing explorer, backed by complete Decimal transaction reports and multichannel fraud investigation."""
from contextlib import nullcontext
from frontend.api_client import APIError

_PAYMENT_METHODS = ["All methods", "UPI", "IMPS", "NEFT", "CARD", "NETBANKING", "UNKNOWN"]


def render_transaction_explorer(st, api, transactions, accounts=None):
    st.caption('IST calendar. Only successful non-reversal records count in metrics; all statuses remain visible in results.')
    account_options = [("All accounts", None)]
    for acc in accounts or []:
        ref = acc.get("account_ref")
        if ref:
            label = f"{acc.get('account_type', 'ACCOUNT')} ({acc.get('account_number', ref)})"
            account_options.append((label, ref))
    filter_ctx = st.container(key="tx-filter-panel") if hasattr(st, "container") else nullcontext()
    with filter_ctx:
        with st.form('transaction_search_form'):
            f1, f2, f3, f_acct = st.columns([1.4, 1, 1, 1.2])
            merchant = f1.text_input('Merchant contains', placeholder='e.g. DMart, Amazon')
            categories = sorted({str(r['category']) for r in transactions if r.get('category')})
            category = f2.selectbox('Category', ['All categories'] + categories)
            kind = f3.selectbox('Transaction type', ['All types', 'DEBIT', 'CREDIT'])
            selected_acct_label = f_acct.selectbox('Account', [lbl for lbl, _ in account_options])
            selected_account_ref = dict(account_options).get(selected_acct_label)
            f4, f5, f6, f7 = st.columns(4)
            minimum = f4.number_input('Minimum amount (₹)', min_value=0.0, value=0.0, step=500.0)
            maximum = f5.number_input('Maximum amount (₹)', min_value=0.0, value=0.0, step=500.0, help='0 means no upper limit.')
            start = f6.date_input('From date', value=None)
            end = f7.date_input('To date', value=None)
            p1, p2 = st.columns([1, 1])
            payment_method = p1.selectbox('Payment method', _PAYMENT_METHODS)
            only_suspicious = p2.checkbox('Only suspicious indicators', value=False)
            submitted = st.form_submit_button('Apply Filters', type='primary', width='stretch')
    payload = {}
    if selected_account_ref:
        payload['account_ref'] = selected_account_ref
    if merchant.strip():
        payload['merchant'] = merchant.strip()
    if category != 'All categories':
        payload['category'] = category
    if kind != 'All types':
        payload['transaction_type'] = kind
    if minimum:
        payload['min_amount'] = str(minimum)
    if maximum:
        payload['max_amount'] = str(maximum)
    if start:
        payload['start_date'] = start.isoformat()
    if end:
        payload['end_date'] = end.isoformat()
    if bool(start) != bool(end) or (start and start > end) or (maximum and minimum > maximum):
        st.error('Provide ordered date pairs and minimum/maximum amounts.')
        return
    try:
        result = api.get_transaction_intelligence(payload if submitted else {})
    except APIError as exc:
        st.error(str(exc))
        return
    from frontend.components.fintech_ui import format_inr

    summary = result['summary']
    a, b, c = st.columns(3)
    a.metric('Matching Transactions', summary['matching_count'])
    b.metric('Total Debits', format_inr(summary['total_debits']))
    c.metric('Total Credits', format_inr(summary['total_credits']))

    results_ctx = st.container(key="tx-results-panel") if hasattr(st, "container") else nullcontext()
    with results_ctx:
        st.markdown('### Transaction Results')
        tx_rows = result.get('transactions') or []
        formatted_rows = [
            {
                'Date': r.get('transaction_date') or '—',
                'Merchant': r.get('merchant') or r.get('description') or 'Unknown',
                'Category': str(r.get('category') or 'General').title(),
                'Payment Method': str(r.get('payment_method') or 'UNKNOWN'),
                'Type': str(r.get('transaction_type') or '—').upper(),
                'Amount': format_inr(r.get('amount') or 0),
                'Status': str(r.get('status') or 'SUCCESS').upper(),
                'Reference': r.get('transaction_ref') or '—',
            }
            for r in tx_rows
        ]
        if not tx_rows:
            st.info('No transactions matched your active filter criteria.')
        st.dataframe(formatted_rows, hide_index=True, width='stretch')

        if result.get('results_truncated'):
            st.info('Results are truncated; aggregate totals cover all matching valid records.')

    if hasattr(st, 'expander') and hasattr(st, 'container'):
        diag_ctx = st.expander(
            'Technical Diagnostics & Ledger Audit (Optional)',
            expanded=False,
            key='tx-tech-diagnostics',
            on_change='rerun',
        )
        diag_open = bool(getattr(diag_ctx, 'open', False))
    elif hasattr(st, 'expander'):
        diag_ctx = st.expander('Technical Diagnostics & Ledger Audit (Optional)', expanded=False)
        diag_open = True
    else:
        diag_ctx = nullcontext()
        diag_open = True
    if diag_open:
        with diag_ctx:
            st.caption(
                'Optional ledger rollups and balance-movement diagnostics computed from successful synthetic records. '
                'This is not independent bank reconciliation.'
            )
            movement = result.get('movement') or {}
            if isinstance(movement, dict) and movement and hasattr(st, 'columns'):
                m1, m2, m3 = st.columns(3)
                net_chg = movement.get('net_change') if 'net_change' in movement else movement.get('net_movement')
                m1.metric('Net Ledger Movement', format_inr(net_chg) if net_chg is not None else '—')
                m2.metric(
                    'Historical Balance Verified',
                    'Yes' if movement.get('historical_balance_verified') else 'No (Synthetic)',
                )
                m3.metric('Matching Records', summary.get('matching_count', 0))
            if result.get('category_spending'):
                st.markdown('**Category Spending Breakdown**')
                st.dataframe(result['category_spending'], hide_index=True, width='stretch')
            if result.get('merchant_spending'):
                st.markdown('**Merchant Spending Breakdown**')
                st.dataframe(result['merchant_spending'], hide_index=True, width='stretch')
            if result.get('largest_transactions'):
                st.markdown('**Largest Successful Transactions**')
                st.dataframe(result['largest_transactions'], hide_index=True, width='stretch')
            for warning in result.get('limitations') or []:
                st.caption(warning)
            diag_payload = {
                'successful_record_summary': summary,
                'recorded_balance_movement': result.get('movement'),
                'daily_spending': result.get('daily_spending'),
                'weekly_spending': result.get('weekly_spending'),
            }
            if hasattr(st, 'toggle') and hasattr(st, 'json'):
                if st.toggle('Show raw diagnostic JSON', value=False, key='tx-diag-raw-json'):
                    st.json(diag_payload)
            elif hasattr(st, 'json'):
                st.json(diag_payload)
            else:
                st.write('Technical diagnostics and audit details', diag_payload)

    if hasattr(api, 'get_payment_transactions'):
        _render_multichannel_investigation(st, api, payment_method, only_suspicious, start, end)


def _render_multichannel_investigation(st, api, payment_method, only_suspicious, start, end):
    st.markdown('### Multichannel Fraud Intelligence & Investigation')
    st.caption(
        'Existing records without verified payment-rail metadata remain UNKNOWN. '
        'Controlled synthetic scenarios are explicitly labeled and use simulated network references.'
    )
    params = {}
    if payment_method != 'All methods':
        params['payment_method'] = payment_method
    if only_suspicious:
        params['only_suspicious'] = True
    if start and end:
        params['start_date'] = start.isoformat()
        params['end_date'] = end.isoformat()
    try:
        intel = api.get_payment_transactions(params)
    except APIError as exc:
        st.error(str(exc))
        return
    if not isinstance(intel, dict) or not isinstance(intel.get('summary'), dict):
        return

    import html
    from frontend.components.fintech_ui import format_inr, render_kpi_card_html

    pm_sum = intel.get('summary') or {}
    if pm_sum.get('synthetic_count', 0) > 0:
        st.info(
            'Controlled Synthetic Payment Scenarios Active — '
            'Synthetic UPI/IMPS/NEFT records are labeled SYNTHETIC and use simulated references. '
            'They are not real bank or payment-network transactions.'
        )
    c1, c2, c3, c4 = st.columns(4)
    if hasattr(st, 'container'):
        c1.markdown(
            render_kpi_card_html(
                'Inspected Records',
                str(pm_sum.get('matching_count', 0)),
                'Total screened entries',
                '🔍',
                accent='emerald',
            ),
            unsafe_allow_html=True,
        )
        c2.markdown(
            render_kpi_card_html(
                'Suspicious Indicators',
                str(pm_sum.get('suspicious_count', 0)),
                'Flagged for review',
                '🛡️',
                accent='violet',
            ),
            unsafe_allow_html=True,
        )
        c3.markdown(
            render_kpi_card_html(
                'Synthetic Scenarios',
                str(pm_sum.get('synthetic_count', 0)),
                'Simulated test rails',
                '🧪',
                accent='violet',
            ),
            unsafe_allow_html=True,
        )
        c4.markdown(
            render_kpi_card_html(
                'UNKNOWN Rail Rows',
                str(pm_sum.get('unknown_method_count', 0)),
                'Unverified rail metadata',
                '❓',
                accent='emerald',
            ),
            unsafe_allow_html=True,
        )
    else:
        c1.metric('Inspected records', pm_sum.get('matching_count', 0))
        c2.metric('Suspicious indicators', pm_sum.get('suspicious_count', 0))
        c3.metric('Synthetic scenario rows', pm_sum.get('synthetic_count', 0))
        c4.metric('UNKNOWN rail rows', pm_sum.get('unknown_method_count', 0))

    rows = intel.get('transactions') or []
    if not rows:
        st.info('No transactions match the selected payment-rail or risk filter.')
        return

    def _severity_label(sev):
        s = str(sev or 'NONE').upper()
        if s in {'CRITICAL', 'HIGH'}:
            return f'🔴 {s}'
        if s == 'MEDIUM':
            return f'🟠 {s}'
        if s == 'LOW':
            return f'🟢 {s}'
        return f'⚪ {s}'

    display_rows = [
        {
            'Reference': r.get('transaction_ref') or '—',
            'Date': r.get('transaction_date') or '—',
            'Rail': r.get('payment_method', 'UNKNOWN'),
            'Data Origin': 'Synthetic Scenario' if r.get('is_synthetic') else 'Recorded (UNKNOWN rail)' if r.get('payment_method') == 'UNKNOWN' else 'Recorded',
            'Merchant': r.get('merchant') or '—',
            'Beneficiary': r.get('beneficiary') or '—',
            'Amount': format_inr(r.get('amount') or 0),
            'Severity': _severity_label(r.get('severity')),
            'Risk Score': f"{r.get('risk_score', 0)}/100",
            'Indicators': ', '.join(r.get('indicator_codes') or []) or 'None',
        }
        for r in rows
    ]
    st.dataframe(display_rows, hide_index=True, width='stretch')
    for lim in intel.get('limitations') or []:
        st.caption(lim)

    selectable = [r['transaction_ref'] for r in rows if r.get('transaction_ref')]
    row_by_ref = {r['transaction_ref']: r for r in rows if r.get('transaction_ref')}
    if selectable and hasattr(api, 'get_payment_investigation'):
        inv_ctx = st.container(key='tx-investigation-card') if hasattr(st, 'container') else nullcontext()
        with inv_ctx:
            st.markdown('#### Transaction Investigation Detail')
            st.caption(
                'Inspect automated risk screening indicators and chronological context for any transaction. '
                'Screening indicators are advisory signals and do not represent confirmed fraud.'
            )

            def _fmt_tx_option(ref: str) -> str:
                r = row_by_ref.get(ref) or {}
                merch = r.get('merchant') or r.get('beneficiary') or 'Transaction'
                amt = format_inr(r.get('amount') or 0)
                rail = r.get('payment_method') or 'UNKNOWN'
                sev_txt = str(r.get('severity') or 'LOW').upper()
                short_r = f"{ref[:12]}…" if len(ref) > 14 else ref
                return f"{merch} · {amt} · {rail} · {sev_txt} ({short_r})"

            selected_ref = st.selectbox(
                'Select transaction to inspect',
                selectable,
                format_func=_fmt_tx_option,
            )
            if selected_ref:
                try:
                    inv = api.get_payment_investigation(selected_ref)
                except APIError as exc:
                    st.error(str(exc))
                    return
                assess = inv.get('assessment') or {}
                sev = str(assess.get('severity') or 'NONE').upper()
                sev_cls = 'high' if sev in {'CRITICAL', 'HIGH'} else 'medium' if sev == 'MEDIUM' else 'low'
                sev_icon = '🔴' if sev in {'CRITICAL', 'HIGH'} else '🟠' if sev == 'MEDIUM' else '🟢'
                try:
                    score_num = max(0, min(100, int(float(assess.get('risk_score', 0) or 0))))
                except (TypeError, ValueError):
                    score_num = 0
                raw_nature = str(assess.get('assessment_nature') or 'SCREENING_INDICATORS_ONLY')
                nature_label = raw_nature.replace('_', ' ').title()
                if hasattr(st, 'container'):
                    st.markdown(
                        f'<div class="vs-inv-summary-row">'
                        f'<span class="vs-severity-badge vs-sev-{sev_cls}">{sev_icon} {html.escape(sev)} RISK</span>'
                        f'<span class="vs-score-chip tabular-nums">Risk Score: <b>{score_num}/100</b>'
                        f'<span class="vs-score-track" aria-hidden="true"><span class="vs-score-fill vs-sev-{sev_cls}" style="width:{score_num}%"></span></span></span>'
                        f'<span class="vs-nature-pill">{html.escape(nature_label)}</span>'
                        f'<span class="vs-screening-tag">Screening Only · Not Confirmed Fraud</span>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                else:
                    st.write(f"Risk severity: {sev} | Score: {score_num}/100 | Nature: {raw_nature}")

                if hasattr(st, 'expander') and hasattr(st, 'container'):
                    trace_ctx = st.expander(
                        'Investigation Timeline & Evidence Summary',
                        expanded=False,
                        key=f'tx-inv-trace-{selected_ref}',
                        on_change='rerun',
                    )
                    trace_open = bool(getattr(trace_ctx, 'open', False))
                elif hasattr(st, 'expander'):
                    trace_ctx = st.expander('Investigation Timeline & Evidence Summary', expanded=False)
                    trace_open = True
                else:
                    trace_ctx = nullcontext()
                    trace_open = True

                if trace_open:
                    with trace_ctx:
                        indicators = assess.get('indicators') or []
                        if indicators:
                            st.markdown('**Risk Indicators**')
                            if hasattr(st, 'container'):
                                ind_cards = []
                                for ind in indicators:
                                    if isinstance(ind, dict):
                                        code = html.escape(str(ind.get('indicator_code') or ind.get('code') or 'INDICATOR').replace('_', ' ').title())
                                        raw_code = html.escape(str(ind.get('indicator_code') or ind.get('code') or ''))
                                        expl = html.escape(str(ind.get('explanation') or ind.get('description') or ind.get('summary') or 'Flagged by screening rules.'))
                                        weight = ind.get('weight') or ind.get('points') or ind.get('score_impact')
                                        wt_html = f'<span class="vs-inv-wt">+{html.escape(str(weight))} pts</span>' if weight is not None else ''
                                        ind_cards.append(
                                            f'<div class="vs-inv-item">'
                                            f'<div class="vs-inv-item-head"><span class="vs-inv-code">{code}</span>'
                                            f'<span class="vs-inv-raw-code">{raw_code}</span>{wt_html}</div>'
                                            f'<div class="vs-inv-item-body">{expl}</div></div>'
                                        )
                                    else:
                                        ind_cards.append(f'<div class="vs-inv-item"><div class="vs-inv-item-body">{html.escape(str(ind))}</div></div>')
                                st.markdown(f'<div class="vs-inv-list">{"".join(ind_cards)}</div>', unsafe_allow_html=True)
                            else:
                                st.write(indicators)

                        timeline = inv.get('timeline') or []
                        if timeline:
                            st.markdown('**Investigation Timeline**')
                            if hasattr(st, 'container'):
                                tl_items = []
                                for ev in timeline:
                                    if isinstance(ev, dict):
                                        role_lbl = html.escape(str(ev.get('role') or ev.get('event_type') or 'EVENT').replace('_', ' ').title())
                                        ts_lbl = html.escape(str(ev.get('transaction_date') or ev.get('occurred_at') or ev.get('timestamp') or ''))
                                        merch_lbl = html.escape(str(ev.get('merchant') or ev.get('beneficiary') or ev.get('summary') or ''))
                                        amt_raw = ev.get('amount')
                                        amt_lbl = html.escape(format_inr(amt_raw)) if amt_raw is not None else ''
                                        ref_raw = str(ev.get('transaction_ref') or '')
                                        ref_short = html.escape(f"{ref_raw[:14]}…" if len(ref_raw) > 16 else ref_raw)
                                        meta_bits = [b for b in (ts_lbl, merch_lbl, amt_lbl, f"Ref: {ref_short}" if ref_short else '') if b]
                                        meta_str = ' · '.join(meta_bits) if meta_bits else 'Recorded timeline entry'
                                        tl_items.append(
                                            f'<div class="vs-tl-row">'
                                            f'<span class="vs-tl-dot" aria-hidden="true"></span>'
                                            f'<div class="vs-tl-content">'
                                            f'<span class="vs-tl-badge">{role_lbl}</span>'
                                            f'<span class="vs-tl-meta">{meta_str}</span>'
                                            f'</div></div>'
                                        )
                                    else:
                                        tl_items.append(f'<div class="vs-tl-row"><span class="vs-tl-dot"></span><div class="vs-tl-content"><span class="vs-tl-meta">{html.escape(str(ev))}</span></div></div>')
                                st.markdown(f'<div class="vs-tl-list">{"".join(tl_items)}</div>', unsafe_allow_html=True)
                            else:
                                st.write(timeline)

                        def _render_fact_section(heading: str, items, icon: str, cls_name: str):
                            if not items:
                                return
                            st.markdown(f'**{heading}**')
                            if hasattr(st, 'container'):
                                li_html = []
                                for entry in items:
                                    if isinstance(entry, dict):
                                        parts = [f"<b>{html.escape(str(k).replace('_', ' ').title())}:</b> {html.escape(str(v))}" for k, v in entry.items()]
                                        body = ' · '.join(parts)
                                    else:
                                        body = html.escape(str(entry))
                                    li_html.append(f'<div class="vs-fact-row {cls_name}"><span class="vs-fact-ico">{icon}</span><span>{body}</span></div>')
                                st.markdown(f'<div class="vs-fact-list">{"".join(li_html)}</div>', unsafe_allow_html=True)
                            else:
                                st.write(items)

                        _render_fact_section('Observed Facts', inv.get('observed_facts'), '✓', 'fact-observed')
                        _render_fact_section('Inferred Patterns', inv.get('inferred_patterns'), '🔎', 'fact-inferred')
                        _render_fact_section('Unknown Information & Limitations', inv.get('unknown_information'), '❓', 'fact-unknown')

                        if assess.get('supporting_transaction_refs'):
                            st.markdown('**Related Transaction References**')
                            if hasattr(st, 'container'):
                                chips = ''.join(
                                    f'<code class="vs-ref-chip">{html.escape(str(x))}</code>'
                                    for x in assess['supporting_transaction_refs']
                                )
                                st.markdown(f'<div class="vs-ref-chip-row">{chips}</div>', unsafe_allow_html=True)
                            else:
                                st.write(', '.join(str(x) for x in assess['supporting_transaction_refs']))

                        for disc in inv.get('disclosures') or []:
                            st.caption(disc)

                # Plain-language data notes instead of a raw JSON payload.
                notes = [str(n) for n in (assess.get('data_quality_limitations') or []) if n]
                if notes and hasattr(st, 'expander'):
                    with st.expander(f'About this check · {len(notes)} data note{"s" if len(notes) != 1 else ""}', expanded=False):
                        rows = ''.join(f'<li>{html.escape(n)}</li>' for n in notes)
                        st.markdown(
                            '<div class="vs-data-notes"><p>These notes explain what the automated screening '
                            'could not verify. They are not signs of fraud.</p>'
                            f'<ul>{rows}</ul></div>',
                            unsafe_allow_html=True,
                        )
