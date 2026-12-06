"""Reusable design-token components and fintech UI renderers for VaaniShield 2.0.

Provides modern, light-theme fintech components with royal indigo and emerald accents.
All returned HTML strings are strictly stripped of leading indentation via textwrap.dedent
to ensure Streamlit markdown parses them as raw HTML rather than indented code blocks.
"""

from __future__ import annotations

import html
import re
import textwrap


def format_inr(amount: float | int | str | None) -> str:
    """Format an amount as Indian Rupee (e.g. ₹1,42,500.00)."""
    if amount is None or amount == "":
        return "₹0.00"
    try:
        val = float(amount)
    except (ValueError, TypeError):
        return f"₹{html.escape(str(amount))}"

    is_neg = val < 0
    val = abs(val)
    parts = f"{val:.2f}".split(".")
    integer_part = parts[0]
    decimal_part = parts[1]

    if len(integer_part) > 3:
        last_three = integer_part[-3:]
        remaining = integer_part[:-3]
        groups = []
        while len(remaining) > 2:
            groups.insert(0, remaining[-2:])
            remaining = remaining[:-2]
        if remaining:
            groups.insert(0, remaining)
        formatted_int = ",".join(groups) + "," + last_three
    else:
        formatted_int = integer_part

    sign = "- " if is_neg else ""
    return f"{sign}₹{formatted_int}.{decimal_part}"


def get_category_icon(category: str | None) -> str:
    """Return a modern contextual icon for transaction categories."""
    if not category:
        return "💳"
    cat = str(category).lower()
    if any(k in cat for k in ("shop", "retail", "store", "dmart", "amazon", "flipkart")):
        return "🛍️"
    if any(k in cat for k in ("food", "dine", "dining", "restaur", "zomato", "swiggy", "cafe")):
        return "☕"
    if any(k in cat for k in ("util", "bill", "electric", "water", "gas", "recharge", "broadband")):
        return "⚡"
    if any(k in cat for k in ("travel", "flight", "train", "uber", "ola", "transport", "fuel", "petrol")):
        return "🚗"
    if any(k in cat for k in ("salary", "payroll", "wage", "income", "credit", "interest")):
        return "💰"
    if any(k in cat for k in ("health", "med", "pharmacy", "doctor", "hospital")):
        return "🏥"
    if any(k in cat for k in ("entertain", "movie", "netflix", "prime", "music", "game")):
        return "🎬"
    if any(k in cat for k in ("invest", "sip", "mutual", "stock", "deposit")):
        return "📈"
    if any(k in cat for k in ("transfer", "upi", "p2p", "neft", "imps", "rtgs")):
        return "⇄"
    return "💳"


def render_balance_hero_html(
    balance: float,
    account_number: str = "",
    account_type: str = "SAVINGS",
    customer_name: str = "",
    is_visible: bool = True,
    monthly_inflow: float = 0.0,
) -> str:
    """Render a premium royal indigo digital banking balance hero card without leading indentation."""
    formatted_bal = html.escape(format_inr(balance)) if is_visible else "₹ ••••••••"
    raw_acc = str(account_number or "")
    masked_acc = html.escape(f"•••• •••• •••• {raw_acc[-4:]}" if len(raw_acc) >= 4 else raw_acc)
    safe_name = html.escape(str(customer_name or ""))
    safe_type = html.escape(str(account_type or "SAVINGS").upper())
    inflow_text = html.escape(format_inr(monthly_inflow)) if is_visible else "₹ •••••"

    raw_html = f"""
<div class="fintech-hero-card">
  <div class="hero-card-glow"></div>
  <div class="hero-card-inner">
    <div class="hero-card-top">
      <div class="hero-brand-tag">
        <span class="hero-bank-icon">🛡️</span>
        <div>
          <span class="hero-bank-title">VAANISHIELD SECURE BANKING</span>
          <span class="hero-account-badge">{safe_type} ACCOUNT · ACTIVE</span>
        </div>
      </div>
      <div class="hero-chip-icon">
        <div class="emv-chip"></div>
      </div>
    </div>
    <div class="hero-balance-section">
      <span class="hero-balance-label">TOTAL AVAILABLE BALANCE</span>
      <div class="hero-balance-row">
        <h1 class="hero-balance-amount">{formatted_bal}</h1>
      </div>
      <span class="hero-account-num">{masked_acc}</span>
    </div>
    <div class="hero-card-bottom">
      <div class="hero-holder-col">
        <span class="hero-meta-label">PRIMARY ACCOUNT HOLDER</span>
        <span class="hero-meta-val">{safe_name}</span>
      </div>
      <div class="hero-inflow-col">
        <span class="hero-meta-label">MONTHLY INFLOW</span>
        <span class="hero-inflow-val">+{inflow_text}</span>
      </div>
      <div class="hero-network-col">
        <span class="hero-rupay-tag">RuPay <i>SELECT</i></span>
      </div>
    </div>
  </div>
</div>
"""
    return textwrap.dedent(raw_html).strip()


def render_stepper_html(steps: list[str], current_index: int) -> str:
    """Render a modern 4-step fintech onboarding progress stepper without leading indentation."""
    items = []
    total = len(steps)
    for idx, name in enumerate(steps):
        is_completed = idx < current_index
        is_active = idx == current_index
        status_cls = "completed" if is_completed else ("active" if is_active else "upcoming")
        num_display = "✓" if is_completed else str(idx + 1)
        safe_name = html.escape(name)
        connector = "<div class='stepper-line'></div>" if idx < total - 1 else ""

        item_html = f"""
<div class="stepper-item {status_cls}">
  <div class="stepper-bubble">{num_display}</div>
  <div class="stepper-text">
    <span class="stepper-step-num">STEP 0{idx+1}</span>
    <span class="stepper-label">{safe_name}</span>
  </div>
  {connector}
</div>
"""
        items.append(textwrap.dedent(item_html).strip())

    joined = "".join(items)
    return textwrap.dedent(f"<div class='fintech-stepper'>{joined}</div>").strip()


def friendly_timestamp(value) -> str:
    """'2026-12-05 16:10:00' -> '05 Dec 2026 · 4:10 PM'; anything else is shown as given."""
    from datetime import datetime as _dt

    text = str(value or "").strip()
    for fmt, with_time in (("%Y-%m-%d %H:%M:%S", True), ("%Y-%m-%dT%H:%M:%S", True), ("%Y-%m-%d %H:%M", True),
                           ("%Y-%m-%dT%H:%M", True), ("%Y-%m-%d", False)):
        try:
            moment = _dt.strptime(text[:19] if with_time and len(text) >= 19 else text[:16] if with_time else text[:10], fmt)
        except ValueError:
            continue
        day = moment.strftime("%d %b %Y")
        return f"{day} · {moment.strftime('%I:%M %p').lstrip('0')}" if with_time else day
    return text


def friendly_category(value) -> str:
    """'GROCERIES' -> 'Groceries'; already-readable labels are kept."""
    text = str(value or "").strip()
    return text.replace("_", " ").title() if text.isupper() else text


def render_transaction_card_html(
    merchant: str,
    amount: float | str,
    date_str: str,
    category: str = "General",
    status: str = "SUCCESS",
    tx_type: str = "DEBIT",
    ref_id: str | None = None,
) -> str:
    """Render a single readable transaction card with category icon and status without leading indentation."""
    icon = get_category_icon(category)
    safe_merchant = html.escape(str(merchant or "Unknown Merchant"))
    safe_cat = html.escape(friendly_category(category or "General"))
    safe_status = html.escape(str(status or "SUCCESS")).upper()
    safe_date = html.escape(friendly_timestamp(date_str))

    is_credit = str(tx_type).upper() == "CREDIT"
    amt_class = "amount-credit" if is_credit else "amount-debit"
    sign_prefix = "+ " if is_credit else "- "

    try:
        amt_val = float(amount)
        formatted_amount = f"{sign_prefix}{format_inr(abs(amt_val))}"
    except (ValueError, TypeError):
        formatted_amount = f"{sign_prefix}₹{html.escape(str(amount))}"

    status_pill_cls = "status-pill-success"
    if safe_status in ("FAILED", "DECLINED"):
        status_pill_cls = "status-pill-error"
    elif safe_status in ("PENDING", "PROCESSING"):
        status_pill_cls = "status-pill-warning"

    # The reference stays available on hover; the row itself reads like a bank statement.
    ref_title = f' title="Ref: {html.escape(str(ref_id), quote=True)}"' if ref_id else ""

    raw_html = f"""
<div class="fintech-tx-row"{ref_title}>
  <div class="tx-left">
    <div class="tx-icon-badge">{icon}</div>
    <div class="tx-details">
      <strong class="tx-merchant-name">{safe_merchant}</strong>
      <div class="tx-sub-meta">
        <span class="tx-date-text">{safe_date}</span>
        <span class="tx-dot-sep">•</span>
        <span class="tx-category-tag">{safe_cat}</span>
      </div>
    </div>
  </div>
  <div class="tx-right">
    <span class="tx-amount {amt_class}">{formatted_amount}</span>
    <span class="tx-status-pill {status_pill_cls}">{safe_status}</span>
  </div>
</div>
"""
    return textwrap.dedent(raw_html).strip()


def render_compact_assistant_tx_html(
    merchant: str,
    amount: str | float,
    date_str: str = "",
    category: str = "",
    status: str = "SUCCESS",
    tx_type: str = "DEBIT",
    ref_id: str = "",
) -> str:
    """Render a compact transaction card optimized for narrow chat panels without leading indentation."""
    icon = get_category_icon(category)
    safe_m = html.escape(str(merchant or "Merchant"))
    safe_c = html.escape(str(category or "General"))
    safe_d = html.escape(str(date_str or ""))
    safe_s = html.escape(str(status or "SUCCESS")).upper()
    safe_ref = html.escape(str(ref_id or "").strip())

    is_credit = str(tx_type).upper() == "CREDIT"
    sign = "+" if is_credit else "-"
    amt_cls = "credit" if is_credit else "debit"
    direction_label = "Credit" if is_credit else "Debit"

    try:
        amt_num = float(amount)
        formatted_amount = f"{sign}{format_inr(abs(amt_num))}"
    except (ValueError, TypeError):
        formatted_amount = f"{sign}₹{html.escape(str(amount))}"

    meta_parts = [part for part in (safe_d, safe_c, direction_label, f"Ref: {safe_ref}" if safe_ref else "") if part]
    meta_text = " · ".join(meta_parts)

    return (
        '<div class="chat-tx-card">'
        '<div class="chat-tx-top">'
        '<div class="chat-tx-merchant">'
        f'<span class="chat-tx-icon">{icon}</span>'
        f'<span class="chat-tx-name">{safe_m}</span>'
        '</div>'
        f'<span class="chat-tx-amt {amt_cls}">{formatted_amount}</span>'
        '</div>'
        '<div class="chat-tx-bottom">'
        f'<span class="chat-tx-meta">{meta_text}</span>'
        f'<span class="chat-tx-badge status-{safe_s.lower()}">{safe_s}</span>'
        '</div>'
        '</div>'
    )


def _markdown_inline_to_html(line: str) -> str:
    """Safely escape HTML and convert inline Markdown (**bold**, *italic*, `code`) into HTML."""
    escaped = html.escape(line)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"__(.+?)__", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(r"`([^`\n]+?)`", r"<code>\1</code>", escaped)
    return escaped


def _markdown_prose_to_html(prose: str) -> str:
    """Safely escape HTML and convert inline Markdown (**bold**, *italic*, headings, lists) into HTML."""
    rendered_lines: list[str] = []
    for raw_line in prose.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        is_bullet = False
        is_summary = bool(
            re.match(r"^(?:\*\*)?(?:Summary|ಸಾರಾಂಶ|सारांश)\s*:(?:\*\*)?", line, re.IGNORECASE)
        )
        if re.match(r"^[-•*]\s+", line):
            is_bullet = True
            line = re.sub(r"^[-•*]\s+", "", line)
        elif re.match(r"^#{1,6}\s+", line):
            line = "**" + re.sub(r"^#{1,6}\s+", "", line).strip("*") + "**"
        escaped = _markdown_inline_to_html(line)
        if is_summary:
            rendered_lines.append(f'<div class="vs-insight-summary">{escaped}</div>')
        elif is_bullet:
            rendered_lines.append(f'<div class="chat-prose-bullet">• {escaped}</div>')
        else:
            rendered_lines.append(f'<div class="chat-prose-line">{escaped}</div>')
    return "".join(rendered_lines)


def _strip_inline_markdown(cell: str) -> str:
    cleaned = re.sub(r"\*\*(.+?)\*\*", r"\1", str(cell or ""))
    cleaned = re.sub(r"__(.+?)__", r"\1", cleaned)
    cleaned = re.sub(r"`([^`]+?)`", r"\1", cleaned)
    return cleaned.strip("*_ ").strip()


def parse_markdown_table_to_compact_cards(text: str) -> tuple[bool, str]:
    """Detect if text contains a markdown table representing transactions or financial rows.

    If so, convert into responsive compact cards so narrow chat windows NEVER wrap 1 letter per line.
    Returns (has_converted, rendered_html_or_original_text).
    """
    if "|" not in text or "---" not in text:
        return False, text

    lines = [line.strip() for line in text.strip().split("\n") if line.strip()]
    if len(lines) < 3:
        return False, text

    table_lines: list[str] = []
    in_table = False
    prefix_lines: list[str] = []
    suffix_lines: list[str] = []

    for line in lines:
        if line.startswith("|") and line.endswith("|"):
            in_table = True
            table_lines.append(line)
        else:
            if not in_table:
                prefix_lines.append(line)
            else:
                suffix_lines.append(line)

    if len(table_lines) < 3:
        return False, text

    header_cols = [_strip_inline_markdown(c).lower() for c in table_lines[0].strip("|").split("|")]

    tx_keywords = ("date", "merchant", "amount", "category", "status", "type", "direction", "description", "balance", "reference", "ref")
    matches = sum(1 for kw in tx_keywords if any(kw in col for col in header_cols))
    if matches < 2:
        return False, text

    col_map: dict[str, int] = {}
    for idx, col in enumerate(header_cols):
        for kw in tx_keywords:
            if kw in col and kw not in col_map:
                col_map[kw] = idx

    cards_html = []
    for row_line in table_lines[2:]:
        cells = [_strip_inline_markdown(c) for c in row_line.strip("|").split("|")]
        if not any(cells):
            continue

        merchant = cells[col_map["merchant"]] if "merchant" in col_map and col_map["merchant"] < len(cells) else ""
        if not merchant and "description" in col_map and col_map["description"] < len(cells):
            merchant = cells[col_map["description"]]
        if not merchant:
            merchant = cells[0] if cells else "Transaction"

        amount = cells[col_map["amount"]] if "amount" in col_map and col_map["amount"] < len(cells) else "0"
        amount_clean = amount.replace("₹", "").replace(",", "").strip()

        date_val = cells[col_map["date"]] if "date" in col_map and col_map["date"] < len(cells) else ""
        category_val = cells[col_map["category"]] if "category" in col_map and col_map["category"] < len(cells) else ""
        status_val = cells[col_map["status"]] if "status" in col_map and col_map["status"] < len(cells) else "SUCCESS"
        type_idx = col_map.get("type", col_map.get("direction"))
        tx_type_val = cells[type_idx] if type_idx is not None and type_idx < len(cells) else ("CREDIT" if "+" in str(amount) else "DEBIT")
        ref_idx = col_map.get("reference", col_map.get("ref"))
        ref_val = cells[ref_idx] if ref_idx is not None and ref_idx < len(cells) else ""

        cards_html.append(
            render_compact_assistant_tx_html(
                merchant=merchant,
                amount=amount_clean,
                date_str=date_val,
                category=category_val,
                status=status_val,
                tx_type=tx_type_val,
                ref_id=ref_val,
            )
        )

    prefix_text = "\n".join(prefix_lines)
    suffix_text = "\n".join(suffix_lines)
    prefix_html = f"<div class='chat-text-prose'>{_markdown_prose_to_html(prefix_text)}</div>" if prefix_lines else ""
    cards_container = f"<div class='chat-tx-container'>{''.join(cards_html)}</div>"
    suffix_html = f"<div class='chat-text-prose'>{_markdown_prose_to_html(suffix_text)}</div>" if suffix_lines else ""

    result = f"{prefix_html}{cards_container}{suffix_html}"
    return True, textwrap.dedent(result).strip()


def render_empty_state_html(title: str, subtitle: str, icon: str = "📭") -> str:
    """Render a clean, light-theme fintech empty-state card."""
    safe_title = html.escape(title)
    safe_sub = html.escape(subtitle)
    safe_icon = html.escape(icon)
    return textwrap.dedent(f"""
        <div class="vaani-empty-state">
          <div class="vaani-empty-icon">{safe_icon}</div>
          <div class="vaani-empty-title">{safe_title}</div>
          <div class="vaani-empty-subtitle">{safe_sub}</div>
        </div>
    """).strip()


def render_page_header_html(title: str, subtitle: str, badge: str = "") -> str:
    """Render a unified page header banner with consistent typographic hierarchy."""
    safe_title = html.escape(title)
    safe_sub = html.escape(subtitle)
    badge_html = f'<span class="vaani-header-badge">{html.escape(badge)}</span>' if badge else ""
    return textwrap.dedent(f"""
        <div class="vaani-page-header">
          {badge_html}
          <h2 class="vaani-page-title">{safe_title}</h2>
          <p class="vaani-page-subtitle">{safe_sub}</p>
        </div>
    """).strip()


def render_overview_hero_html(
    balance: float,
    account_number: str = "0001",
    account_type: str = "SAVINGS",
    is_visible: bool = True,
    status: str = "ACTIVE",
) -> str:
    """Render the royal-violet Overview hero balance card matching the design system."""
    formatted_bal = format_inr(balance) if is_visible else "₹ ••••••••"
    raw_num = str(account_number or "0001")
    masked_acc = f"•••• •••• •••• {raw_num[-4:]}" if len(raw_num) >= 4 else raw_num
    safe_type = html.escape(str(account_type or "SAVINGS").upper())
    safe_status = html.escape(str(status or "ACTIVE").upper())
    return textwrap.dedent(f"""
<div class="vs-hero-balance-card">
  <div class="vs-hero-top-row">
    <span class="vs-hero-status-pill"><span class="vs-dot-live"></span>PRIMARY {safe_type} • {safe_status}</span>
  </div>
  <div class="vs-hero-acct-num">{html.escape(masked_acc)}</div>
  <div class="vs-hero-bal-label">Available Balance</div>
  <div class="vs-hero-bal-value tabular-nums">{html.escape(formatted_bal)}</div>
</div>
""").strip()


def render_kpi_card_html(
    title: str,
    value: str,
    status_pill: str,
    icon: str,
    accent: str = "emerald",
) -> str:
    """Render a compact bordered KPI card with tabular numerals."""
    safe_title = html.escape(title)
    safe_val = html.escape(value)
    safe_pill = html.escape(status_pill)
    safe_icon = html.escape(icon)
    accent_cls = "vs-kpi-violet" if accent == "violet" else "vs-kpi-emerald"
    return textwrap.dedent(f"""
<div class="vs-kpi-card {accent_cls}">
  <div class="vs-kpi-head">
    <span class="vs-kpi-title">{safe_title}</span>
    <span class="vs-kpi-icon-badge">{safe_icon}</span>
  </div>
  <div class="vs-kpi-value tabular-nums">{safe_val}</div>
  <div class="vs-kpi-pill">{safe_pill}</div>
</div>
""").strip()


def render_financial_health_html(
    needs_amt: float,
    wants_amt: float,
    savings_rate: float,
    total_spent: float = 0.0,
) -> str:
    """Render the Financial Health 50/30/20 card with segmented purple-and-emerald progress bar."""
    needs_val = max(0.0, float(needs_amt or 0.0))
    wants_val = max(0.0, float(wants_amt or 0.0))
    sav_rate = max(0.0, min(100.0, float(savings_rate or 0.0)))
    spent_base = max(float(total_spent or 0.0), needs_val + wants_val, 1.0)
    needs_pct = round(min(100.0, (needs_val / spent_base) * (100.0 - sav_rate)), 1)
    wants_pct = round(min(100.0 - needs_pct, (wants_val / spent_base) * (100.0 - sav_rate)), 1)
    sav_pct = round(max(0.0, 100.0 - needs_pct - wants_pct), 1)
    return textwrap.dedent(f"""
<div class="vs-health-card">
  <div class="vs-health-header">
    <div>
      <div class="vs-health-title">Financial Health · 50/30/20 Budget Allocation</div>
      <div class="vs-health-sub">Live breakdown of needs, lifestyle wants, and monthly savings</div>
    </div>
    <span class="vs-health-badge tabular-nums">{sav_rate:.1f}% Savings Rate</span>
  </div>
  <div class="vs-segmented-bar" aria-label="50/30/20 allocation bar">
    <div class="vs-seg-needs" style="width:{max(needs_pct, 4):.1f}%"></div>
    <div class="vs-seg-wants" style="width:{max(wants_pct, 4):.1f}%"></div>
    <div class="vs-seg-savings" style="width:{max(sav_pct, 4):.1f}%"></div>
  </div>
  <div class="vs-health-grid">
    <div class="vs-health-col">
      <div class="vs-health-dot-row"><span class="vs-dot needs"></span><b>Needs (50% target)</b></div>
      <div class="vs-health-amt tabular-nums">{html.escape(format_inr(needs_val))}</div>
      <div class="vs-health-desc">{needs_pct:.1f}% of inflow</div>
    </div>
    <div class="vs-health-col">
      <div class="vs-health-dot-row"><span class="vs-dot wants"></span><b>Wants (30% target)</b></div>
      <div class="vs-health-amt tabular-nums">{html.escape(format_inr(wants_val))}</div>
      <div class="vs-health-desc">{wants_pct:.1f}% of inflow</div>
    </div>
    <div class="vs-health-col">
      <div class="vs-health-dot-row"><span class="vs-dot savings"></span><b>Savings (20% target)</b></div>
      <div class="vs-health-amt tabular-nums">{sav_rate:.1f}%</div>
      <div class="vs-health-desc">Target 20.0%+</div>
    </div>
  </div>
</div>
""").strip()


def _extract_insight_parts(text: str) -> tuple[list[str], list[tuple[str, str]], list[str], list[str]]:
    """Extract real metrics, takeaways, and compliance/audit notes from assistant text without inventing data."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    summary_items: list[tuple[int, str]] = []
    metric_items: list[tuple[int, str, str, str]] = []
    takeaways: list[str] = []
    compliance_lines: list[str] = []

    compliance_markers = (
        "advisory only",
        "synthetic",
        "not independent bank verification",
        "not a verified finding",
        "disclaimer",
        "audit",
        "no payment or change has been made",
        "no change has been made",
        "does not affect any real bank account",
        "insuff",
    )
    metric_line_re = re.compile(
        r"^(?:[-*•]\s*)?(?:\*\*)?([A-Za-z][A-Za-z0-9 /\-()]{2,36})(?:\*\*)?\s*[:—\-]\s*(₹\s?[\d,]+(?:\.\d{1,2})?|INR\s?[\d,]+(?:\.\d{1,2})?|\d+(?:\.\d+)?%)\s*$"
    )
    numbered_item_re = re.compile(r"^\d+\.\s+")
    has_numbered_items = any(numbered_item_re.match(ln) for ln in lines)

    for idx, ln in enumerate(lines):
        low = ln.casefold()
        if any(marker in low for marker in compliance_markers) and not any(
            warn in low for warn in ("warning", "high-risk", "do not share", "scam", "fraud", "blocked")
        ):
            compliance_lines.append(ln)
            continue
        m_metric = metric_line_re.match(ln)
        if m_metric and len(metric_items) < 4:
            label = m_metric.group(1).strip(" *:-")
            val = m_metric.group(2).strip()
            metric_items.append((idx, ln, label, val))
            continue
        is_tx_subdetail = has_numbered_items and (
            "**date:**" in low
            or "**category:**" in low
            or "**status:**" in low
            or "**direction:**" in low
            or "ದಿನಾಂಕ" in low
            or "दिनांक" in low
        )
        if (
            not is_tx_subdetail
            and (ln.startswith("- ") or ln.startswith("• "))
            and len(ln) <= 160
            and len(takeaways) < 4
        ):
            cleaned = ln.lstrip("-• ").strip()
            if not cleaned.endswith(":"):
                takeaways.append(cleaned)
                continue
        summary_items.append((idx, ln))

    if len(metric_items) < 2:
        for idx, raw_ln, _, _ in metric_items:
            summary_items.append((idx, raw_ln))
        summary_items.sort(key=lambda item: item[0])
        metrics: list[tuple[str, str]] = []
    else:
        metrics = [(lbl, val) for _, _, lbl, val in metric_items]

    summary_lines = [ln for _, ln in summary_items]
    if not summary_lines and lines:
        summary_lines = lines[:2]
    return summary_lines, metrics, takeaways, compliance_lines


def render_vaani_insight_card_html(
    text: str,
    timestamp: str = "",
    verified: bool = True,
    tone: str = "default",
    preserve_order: bool = False,
) -> str:
    """Render an assistant response as a structured Vaani Insight card with intact HTML.

    ``preserve_order`` keeps every line where the agent wrote it (questions,
    options and summaries stay in sequence) instead of regrouping bullets.
    """
    converted_table, table_html = parse_markdown_table_to_compact_cards(text)
    if preserve_order and not converted_table:
        body_html = f'<div class="vs-insight-body">{_markdown_prose_to_html(text)}</div>'
        metrics_html = takeaways_html = compliance_html = ""
    elif converted_table:
        body_html = f'<div class="vs-insight-body">{table_html}</div>'
        metrics_html = ""
        takeaways_html = ""
        compliance_html = ""
    else:
        summary_lines, metrics, takeaways, compliance_lines = _extract_insight_parts(text)
        summary_text = "\n".join(summary_lines)
        body_html = f'<div class="vs-insight-body">{_markdown_prose_to_html(summary_text)}</div>'

        if len(metrics) >= 2:
            tiles = "".join(
                f'<div class="vs-insight-metric"><div class="vs-insight-metric-lbl">{html.escape(lbl)}</div>'
                f'<div class="vs-insight-metric-val tabular-nums">{html.escape(val)}</div></div>'
                for lbl, val in metrics
            )
            metrics_html = f'<div class="vs-insight-metric-grid">{tiles}</div>'
        else:
            metrics_html = ""

        if takeaways:
            rows = "".join(
                f'<div class="vs-insight-takeaway"><span class="vs-takeaway-check">✓</span>'
                f'<span class="vs-takeaway-text">{_markdown_inline_to_html(item)}</span></div>'
                for item in takeaways
            )
            takeaways_html = f'<div class="vs-insight-takeaways">{rows}</div>'
        else:
            takeaways_html = ""

        if compliance_lines:
            notes_body = "<br>".join(_markdown_inline_to_html(c) for c in compliance_lines)
            compliance_html = (
                '<details class="vs-insight-compliance">'
                '<summary>Compliance &amp; audit notes</summary>'
                f'<div class="vs-insight-compliance-body">{notes_body}</div>'
                '</details>'
            )
        else:
            compliance_html = ""

    ts_html = f'<span class="vs-insight-ts">{html.escape(timestamp)}</span>' if timestamp else ""
    verified_badge = '<span class="vs-insight-verified">Verified Data</span>' if verified else ""
    tone_cls = f"vs-insight-tone-{html.escape(tone)}"
    card_sections = "".join(
        part for part in (
            '<div class="vs-insight-top-bar"></div>',
            body_html,
            metrics_html,
            takeaways_html,
            compliance_html,
        ) if part
    )
    return (
        f'<div class="vs-insight-wrap {tone_cls}">'
        '<div class="vs-insight-meta-row">'
        '<div class="vs-insight-brand">'
        '<span class="vs-insight-sparkle">✦</span>'
        '<span class="vs-insight-title">Vaani AI</span>'
        f'{verified_badge}'
        '</div>'
        f'{ts_html}'
        '</div>'
        f'<div class="vs-insight-card">{card_sections}</div>'
        '</div>'
    )
