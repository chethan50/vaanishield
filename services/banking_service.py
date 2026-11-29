
from datetime import datetime, timedelta, timezone
import re
import secrets

from services.database import get_connection


_ACCOUNT_REF_RE = re.compile(r"^VSA-[A-F0-9]{24}$")


def ensure_account_public_refs(conn, customer_id: int) -> dict[int, str]:
    """Ensure every account owned by ``customer_id`` has an opaque VSA-... reference."""
    rows = conn.execute(
        """
        SELECT a.account_id, apr.account_ref
        FROM accounts a
        LEFT JOIN account_public_refs apr ON apr.account_id = a.account_id
        WHERE a.customer_id = ?
        """,
        (customer_id,),
    ).fetchall()
    refs: dict[int, str] = {}
    for row in rows:
        account_id = int(row["account_id"])
        ref = row["account_ref"]
        if not ref:
            ref = f"VSA-{secrets.token_hex(12).upper()}"
            conn.execute(
                """
                INSERT OR IGNORE INTO account_public_refs (account_ref, account_id, created_at)
                VALUES (?, ?, datetime('now'))
                """,
                (ref, account_id),
            )
            stored = conn.execute(
                "SELECT account_ref FROM account_public_refs WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            ref = stored["account_ref"] if stored else ref
        refs[account_id] = ref
    return refs


def resolve_customer_account_conn(conn, customer_id: int, account_ref: str) -> dict | None:
    """Resolve an opaque account reference strictly scoped to ``customer_id``."""
    if not isinstance(account_ref, str) or not _ACCOUNT_REF_RE.fullmatch(account_ref.strip()):
        return None
    normalized_ref = account_ref.strip()
    ensure_account_public_refs(conn, customer_id)
    row = conn.execute(
        """
        SELECT a.account_id, a.customer_id, a.account_number, a.account_type,
               a.balance, a.status, a.opened_at, apr.account_ref
        FROM accounts a
        JOIN account_public_refs apr ON apr.account_id = a.account_id
        WHERE apr.account_ref = ? AND a.customer_id = ?
        """,
        (normalized_ref, customer_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _notify_card_security_event(
    customer_key: str,
    *,
    card_ref: str,
    last_four: str,
    card_type: str,
    action: str,
    event_ref: str,
    reason: str | None = None,
    conn=None,
) -> bool:
    from services.notification_service import create_card_security_notification

    return create_card_security_notification(
        customer_key,
        card_ref=card_ref,
        last_four=last_four,
        card_type=card_type,
        action=action,
        reason=reason,
        event_ref=event_ref,
        conn=conn,
    )

CARD_REF_PATTERN = re.compile(r"^VSC-[A-F0-9]{24}$")
LOAN_REF_PATTERN = re.compile(r"^VSL-[A-F0-9]{24}$")
CARD_BLOCK_CONFIRMATION_TTL_SECONDS = 300


class CardServiceError(Exception):
    """Base error for card security operations."""


class CardNotFoundError(CardServiceError):
    """Raised when a card or confirmation is missing for the authenticated customer."""


class AccountNotFoundError(Exception):
    """Raised when an account reference is invalid or not owned by the authenticated customer."""


class CardConflictError(CardServiceError):
    """Raised when a card state or confirmation cannot proceed (reused, expired, already blocked)."""


class CardSessionMismatchError(CardServiceError):
    """Raised when a confirmation belongs to a different authenticated session."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_utc(value: str) -> datetime:
    cleaned = str(value).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_card_public_ref(conn, card_id: int) -> str:
    existing = conn.execute(
        "SELECT card_ref FROM card_public_refs WHERE card_id = ?",
        (card_id,),
    ).fetchone()
    if existing:
        return existing["card_ref"]
    card_ref = f"VSC-{secrets.token_hex(12).upper()}"
    conn.execute(
        """
        INSERT OR IGNORE INTO card_public_refs (card_ref, card_id, created_at)
        VALUES (?, ?, datetime('now'))
        """,
        (card_ref, card_id),
    )
    row = conn.execute(
        "SELECT card_ref FROM card_public_refs WHERE card_id = ?",
        (card_id,),
    ).fetchone()
    return row["card_ref"]


def _resolve_customer_card(conn, customer_id: int, identifier: str):
    """Resolve a card strictly owned by customer_id via opaque card_ref or 4-digit last_four."""
    ident = str(identifier or "").strip()
    if not ident:
        return None
    if CARD_REF_PATTERN.match(ident):
        row = conn.execute(
            """
            SELECT c.card_id, c.card_type, c.last_four, c.status, r.card_ref, cust.customer_key
            FROM cards c
            JOIN accounts a ON c.account_id = a.account_id
            JOIN customers cust ON a.customer_id = cust.customer_id
            JOIN card_public_refs r ON c.card_id = r.card_id
            WHERE r.card_ref = ? AND a.customer_id = ?
            """,
            (ident, customer_id),
        ).fetchone()
        return dict(row) if row else None
    if re.fullmatch(r"\d{4}", ident):
        row = conn.execute(
            """
            SELECT c.card_id, c.card_type, c.last_four, c.status, r.card_ref, cust.customer_key
            FROM cards c
            JOIN accounts a ON c.account_id = a.account_id
            JOIN customers cust ON a.customer_id = cust.customer_id
            LEFT JOIN card_public_refs r ON c.card_id = r.card_id
            WHERE c.last_four = ? AND a.customer_id = ?
            """,
            (ident, customer_id),
        ).fetchone()
        if not row:
            return None
        card = dict(row)
        if not card.get("card_ref"):
            card["card_ref"] = _ensure_card_public_ref(conn, card["card_id"])
        return card
    return None


# --------------------------------------------------
# CUSTOMER PROFILE
# --------------------------------------------------

def get_customer_profile(customer_id):
    conn = get_connection()
    try:
        customer = conn.execute("""
            SELECT customer_id, customer_key, name, email, phone, monthly_income
            FROM customers
            WHERE customer_id = ?
        """, (customer_id,)).fetchone()

        return dict(customer) if customer else None
    finally:
        conn.close()


def get_customer_profile_by_key(customer_key):
    """Retrieve a customer using their stable public key."""
    conn = get_connection()
    try:
        customer = conn.execute("""
            SELECT customer_id, customer_key, name, email, phone, monthly_income
            FROM customers
            WHERE customer_key = ?
        """, (customer_key,)).fetchone()

        return dict(customer) if customer else None
    finally:
        conn.close()


def get_customer_profile_by_reference(customer_reference):
    """Resolve a stable customer key, with numeric-ID compatibility."""
    if isinstance(customer_reference, int):
        return get_customer_profile(customer_reference)

    reference = str(customer_reference).strip()
    if reference.isdecimal():
        return get_customer_profile(int(reference))

    return get_customer_profile_by_key(reference)


def list_customers():
    """Return the customer keys and display names used by the demo UI."""
    conn = get_connection()
    try:
        customers = conn.execute("""
            SELECT customer_key, name
            FROM customers
            ORDER BY name, customer_key
        """).fetchall()

        return [dict(row) for row in customers]
    finally:
        conn.close()


# --------------------------------------------------
# ACCOUNT BALANCE
# --------------------------------------------------

def get_account_balance(customer_id, account_type=None, status=None):
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    conn = get_connection()
    try:
        refs = ensure_account_public_refs(conn, customer_id)
        if conn.in_transaction:
            conn.commit()
        query = """
            SELECT a.account_id, a.account_number, a.account_type, a.balance, a.status,
                   a.opened_at, app.application_ref AS source_application_ref
            FROM accounts a
            LEFT JOIN account_applications app ON app.application_id = a.source_application_id
            WHERE a.customer_id = ?
        """
        params = [customer_id]
        if account_type is not None and str(account_type).strip():
            query += " AND UPPER(a.account_type) = UPPER(?)"
            params.append(str(account_type).strip())
        if status is not None and str(status).strip():
            query += " AND UPPER(a.status) = UPPER(?)"
            params.append(str(status).strip())
        query += " ORDER BY a.account_id ASC"
        accounts = conn.execute(query, params).fetchall()

        results = []
        for row in accounts:
            item = {key: value for key, value in dict(row).items() if value is not None and key != "account_id"}
            item["account_ref"] = refs.get(int(row["account_id"]))
            results.append(item)
        return results
    finally:
        conn.close()


def get_account_detail(customer_id, account_ref: str) -> dict | None:
    """Return one account strictly owned by ``customer_id`` using its public ``account_ref``."""
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    conn = get_connection()
    try:
        resolved = resolve_customer_account_conn(conn, customer_id, account_ref)
        if resolved is None:
            return None
        row = conn.execute(
            """
            SELECT a.account_number, a.account_type, a.balance, a.status,
                   a.opened_at, apr.account_ref, app.application_ref AS source_application_ref
            FROM accounts a
            JOIN account_public_refs apr ON apr.account_id = a.account_id
            LEFT JOIN account_applications app ON app.application_id = a.source_application_id
            WHERE a.account_id = ? AND a.customer_id = ?
            """,
            (resolved["account_id"], customer_id),
        ).fetchone()
        if conn.in_transaction:
            conn.commit()
        if row is None:
            return None
        return {key: value for key, value in dict(row).items() if value is not None}
    finally:
        conn.close()


# --------------------------------------------------
# RECENT TRANSACTIONS
# --------------------------------------------------

def _mask_account_number(value) -> str | None:
    raw = str(value or "").strip()
    return f"••••{raw[-4:]}" if len(raw) >= 4 else (raw or None)


def _has_payment_metadata_table(conn) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transaction_payment_metadata'"
        ).fetchone()
    )


def _infer_payment_method_from_row(row: dict) -> str | None:
    pm = str(row.get("payment_method") or "").strip().upper()
    if pm and pm != "UNKNOWN":
        return pm
    hay = f"{row.get('description') or ''} {row.get('merchant') or ''}".upper()
    for method in ("UPI", "IMPS", "NEFT", "RTGS", "NETBANKING"):
        if re.search(rf"\b{method}\b", hay):
            return method
    if "CARD" in hay or "POS" in hay or "ATM" in hay:
        return "CARD"
    return pm or None


def get_recent_transactions(customer_id, limit=10, account_ref=None, account_type=None, payment_method=None):
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    limit = max(1, min(int(limit), 100))

    conn = get_connection()
    try:
        refs = ensure_account_public_refs(conn, customer_id)
        if conn.in_transaction:
            conn.commit()
        has_pm = _has_payment_metadata_table(conn)
        pm_select = ", pm.payment_method AS payment_method" if has_pm else ", NULL AS payment_method"
        pm_join = "LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id" if has_pm else ""
        query = f"""
            SELECT
                t.transaction_id,
                t.account_id,
                t.transaction_type,
                t.amount,
                t.merchant,
                t.category,
                t.status,
                t.reference_id,
                t.transaction_date,
                t.description,
                a.account_type,
                a.account_number
                {pm_select}
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            {pm_join}
            WHERE a.customer_id = ?
        """
        params = [customer_id]

        if account_ref is not None:
            resolved = resolve_customer_account_conn(conn, customer_id, account_ref)
            if conn.in_transaction:
                conn.commit()
            if resolved is None:
                raise AccountNotFoundError("Account not found.")
            query += " AND a.account_id = ?"
            params.append(resolved["account_id"])
        elif account_type is not None and str(account_type).strip():
            query += " AND UPPER(a.account_type) = UPPER(?)"
            params.append(str(account_type).strip())

        if payment_method is not None and str(payment_method).strip():
            pm_clean = str(payment_method).strip().upper()
            if has_pm:
                query += " AND (UPPER(COALESCE(pm.payment_method, '')) = ? OR UPPER(COALESCE(t.description, '')) LIKE ? OR UPPER(COALESCE(t.merchant, '')) LIKE ?)"
                params.extend([pm_clean, f"%{pm_clean}%", f"%{pm_clean}%"])
            else:
                query += " AND (UPPER(COALESCE(t.description, '')) LIKE ? OR UPPER(COALESCE(t.merchant, '')) LIKE ?)"
                params.extend([f"%{pm_clean}%", f"%{pm_clean}%"])

        query += """
            ORDER BY t.transaction_date DESC,
                     t.transaction_id DESC
            LIMIT ?
        """
        params.append(limit)
        transactions = conn.execute(query, params).fetchall()

        results = []
        include_pm_context = bool(payment_method is not None and str(payment_method).strip())
        for row in transactions:
            item = dict(row)
            acct_id = item.pop("account_id", None)
            raw_acct_num = item.pop("account_number", None)
            if include_pm_context:
                if acct_id is not None and acct_id in refs:
                    item["account_ref"] = refs[int(acct_id)]
                masked = _mask_account_number(raw_acct_num)
                if masked:
                    item["masked_account_number"] = masked
                inferred_pm = _infer_payment_method_from_row(item)
                if inferred_pm:
                    item["payment_method"] = inferred_pm
                else:
                    item.pop("payment_method", None)
            else:
                item.pop("account_type", None)
                pm_val = str(item.get("payment_method") or "").strip().upper()
                if not pm_val or pm_val == "UNKNOWN":
                    item.pop("payment_method", None)
            results.append(item)
        return results
    finally:
        conn.close()


# --------------------------------------------------
# TRANSACTION SEARCH
# --------------------------------------------------

def search_transactions(
    customer_id,
    merchant=None,
    category=None,
    transaction_type=None,
    min_amount=None,
    max_amount=None,
    start_date=None,
    end_date=None,
    account_ref=None,
    account_type=None,
    payment_method=None,
):
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]

    conn = get_connection()
    try:
        refs = ensure_account_public_refs(conn, customer_id)
        if conn.in_transaction:
            conn.commit()
        has_pm = _has_payment_metadata_table(conn)
        pm_select = ", pm.payment_method AS payment_method" if has_pm else ", NULL AS payment_method"
        pm_join = "LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id" if has_pm else ""
        query = f"""
            SELECT
                t.transaction_id,
                t.account_id,
                t.transaction_type,
                t.amount,
                t.merchant,
                t.category,
                t.status,
                t.reference_id,
                t.transaction_date,
                t.description,
                a.account_type,
                a.account_number
                {pm_select}
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            {pm_join}
            WHERE a.customer_id = ?
        """

        params = [customer_id]

        if account_ref is not None:
            resolved = resolve_customer_account_conn(conn, customer_id, account_ref)
            if conn.in_transaction:
                conn.commit()
            if resolved is None:
                raise AccountNotFoundError("Account not found.")
            query += " AND a.account_id = ?"
            params.append(resolved["account_id"])
        elif account_type is not None and str(account_type).strip():
            query += " AND UPPER(a.account_type) = UPPER(?)"
            params.append(str(account_type).strip())

        if payment_method is not None and str(payment_method).strip():
            pm_clean = str(payment_method).strip().upper()
            if has_pm:
                query += " AND (UPPER(COALESCE(pm.payment_method, '')) = ? OR UPPER(COALESCE(t.description, '')) LIKE ? OR UPPER(COALESCE(t.merchant, '')) LIKE ?)"
                params.extend([pm_clean, f"%{pm_clean}%", f"%{pm_clean}%"])
            else:
                query += " AND (UPPER(COALESCE(t.description, '')) LIKE ? OR UPPER(COALESCE(t.merchant, '')) LIKE ?)"
                params.extend([f"%{pm_clean}%", f"%{pm_clean}%"])

        if merchant:
            query += " AND LOWER(t.merchant) LIKE LOWER(?)"
            params.append(f"%{merchant.strip()}%")

        if category:
            query += " AND LOWER(t.category) = LOWER(?)"
            params.append(category.strip())

        if transaction_type:
            query += " AND UPPER(t.transaction_type) = UPPER(?)"
            params.append(transaction_type.strip())

        if min_amount is not None:
            query += " AND t.amount >= ?"
            params.append(min_amount)

        if max_amount is not None:
            query += " AND t.amount <= ?"
            params.append(max_amount)

        if start_date:
            query += " AND DATE(t.transaction_date) >= DATE(?)"
            params.append(start_date)

        if end_date:
            query += " AND DATE(t.transaction_date) <= DATE(?)"
            params.append(end_date)

        query += """
            ORDER BY t.transaction_date DESC,
                     t.transaction_id DESC
        """

        transactions = conn.execute(query, params).fetchall()
        results = []
        include_pm_context = bool(payment_method is not None and str(payment_method).strip())
        for row in transactions:
            item = dict(row)
            acct_id = item.pop("account_id", None)
            raw_acct_num = item.pop("account_number", None)
            if include_pm_context:
                if acct_id is not None and acct_id in refs:
                    item["account_ref"] = refs[int(acct_id)]
                masked = _mask_account_number(raw_acct_num)
                if masked:
                    item["masked_account_number"] = masked
                inferred_pm = _infer_payment_method_from_row(item)
                if inferred_pm:
                    item["payment_method"] = inferred_pm
                else:
                    item.pop("payment_method", None)
            else:
                item.pop("account_type", None)
                pm_val = str(item.get("payment_method") or "").strip().upper()
                if not pm_val or pm_val == "UNKNOWN":
                    item.pop("payment_method", None)
            results.append(item)
        return results
    finally:
        conn.close()


def get_transaction_by_public_reference(customer_id, transaction_ref):
    """Return one transaction only when its opaque public reference is owned by customer_id."""
    if not isinstance(transaction_ref, str) or not transaction_ref.startswith("TR-"):
        return None
    conn = get_connection()
    try:
        has_pm = _has_payment_metadata_table(conn)
        pm_select = ", pm.payment_method AS payment_method" if has_pm else ", NULL AS payment_method"
        pm_join = "LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id" if has_pm else ""
        row = conn.execute(
            f"""SELECT t.transaction_type, t.amount, t.merchant, t.category,
                       t.status, t.transaction_date, t.description
                       {pm_select}
                FROM transaction_public_refs p
                JOIN transactions t ON t.transaction_id = p.transaction_id
                JOIN accounts a ON a.account_id = t.account_id
                {pm_join}
                WHERE p.transaction_ref = ? AND a.customer_id = ?""",
            (transaction_ref, customer_id),
        ).fetchone()
        if not row:
            return None
        item = dict(row)
        pm_val = str(item.get("payment_method") or "").strip().upper()
        if not pm_val or pm_val == "UNKNOWN":
            item.pop("payment_method", None)
        else:
            item["payment_method"] = pm_val
        return item
    finally:
        conn.close()


# --------------------------------------------------
# CARD DETAILS
# --------------------------------------------------

def get_card_details(customer_id):
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    conn = get_connection()
    try:
        available_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(cards)").fetchall()
        }
        optional_card_columns = (
            "card_network", "cardholder_name", "daily_limit", "monthly_limit",
            "credit_limit", "available_credit_limit", "outstanding_amount",
        )
        optional_projection = ",\n                ".join(
            f"c.{name}" if name in available_columns else f"NULL AS {name}"
            for name in optional_card_columns
        )
        cards = conn.execute("""
            SELECT
                c.card_id,
                r.card_ref,
                c.card_type,
                c.last_four,
                c.status,
                c.expiry_date,
                {optional_projection},
                a.balance AS account_balance
            FROM cards c
            JOIN accounts a ON c.account_id = a.account_id
            LEFT JOIN card_public_refs r ON c.card_id = r.card_id
            WHERE a.customer_id = ? AND c.status != 'REMOVED'
            ORDER BY c.card_id
        """.format(optional_projection=optional_projection), (customer_id,)).fetchall()

        results = []
        created_ref = False
        for row in cards:
            item = dict(row)
            if not item.get("card_ref"):
                item["card_ref"] = _ensure_card_public_ref(conn, item["card_id"])
                created_ref = True
            results.append(item)
        if created_ref:
            conn.commit()
        return results
    finally:
        conn.close()


def toggle_card_freeze(*args, **kwargs):
    """Retired numeric/customer-ID mutation; use principal-bound pending actions."""
    raise CardConflictError("Legacy card mutations are retired. Use the authenticated card confirmation workflow.")


def _sanitize_block_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    cleaned = " ".join(str(reason).split()).strip()
    if not cleaned:
        return None
    return cleaned[:160]


def request_customer_card_block(*args, **kwargs):
    raise CardConflictError("Legacy card confirmations are retired. Request a new authenticated pending action.")


def confirm_customer_card_block(*args, **kwargs):
    raise CardConflictError("Legacy card confirmations are retired. Request a new authenticated pending action.")


def request_card_block(*args, **kwargs):
    raise CardConflictError("Numeric card mutations are retired. Use an authenticated opaque card reference.")


def confirm_card_block(*args, **kwargs):
    raise CardConflictError("Numeric card mutations are retired. Use an authenticated opaque card reference.")


def _ensure_loan_public_ref(conn, loan_id: int) -> str:
    """Return existing opaque loan_ref or generate and persist a cryptographically random one."""
    existing = conn.execute(
        "SELECT loan_ref FROM loan_public_refs WHERE loan_id = ?",
        (loan_id,),
    ).fetchone()
    if existing:
        return existing["loan_ref"]
    loan_ref = f"VSL-{secrets.token_hex(12).upper()}"
    conn.execute(
        """
        INSERT OR IGNORE INTO loan_public_refs (loan_ref, loan_id, created_at)
        VALUES (?, ?, datetime('now'))
        """,
        (loan_ref, loan_id),
    )
    row = conn.execute(
        "SELECT loan_ref FROM loan_public_refs WHERE loan_id = ?",
        (loan_id,),
    ).fetchone()
    return row["loan_ref"]


def _resolve_customer_loan(conn, customer_id: int, loan_ref: str):
    """Resolve a loan strictly owned by customer_id via its opaque loan_ref."""
    ident = str(loan_ref or "").strip()
    if not LOAN_REF_PATTERN.match(ident):
        return None
    row = conn.execute(
        """
        SELECT
            l.loan_id,
            r.loan_ref,
            l.account_id,
            l.loan_type,
            l.principal_amount,
            l.interest_rate,
            l.tenure_months,
            l.outstanding_amount,
            l.status,
            l.monthly_emi,
            l.remaining_tenure_months,
            l.next_emi_date,
            l.completion_date
        FROM loans l
        JOIN accounts a ON l.account_id = a.account_id
        JOIN loan_public_refs r ON l.loan_id = r.loan_id
        WHERE r.loan_ref = ? AND a.customer_id = ?
        """,
        (ident, customer_id),
    ).fetchone()
    return dict(row) if row else None


def resolve_customer_loan(customer_id, loan_ref: str, *, include_internal_id: bool = False):
    """Publicly resolve an owned loan by opaque loan_ref, returning None for unknown or foreign refs."""
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    conn = get_connection()
    try:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            return None
        if loan.get("monthly_emi") is None and loan.get("principal_amount") and loan.get("tenure_months"):
            try:
                loan["monthly_emi"] = calculate_emi(
                    float(loan["principal_amount"]),
                    float(loan.get("interest_rate", 0)),
                    int(loan["tenure_months"]),
                )
            except Exception:
                loan["monthly_emi"] = None
        if not include_internal_id:
            loan.pop("loan_id", None)
            loan.pop("account_id", None)
        return loan
    finally:
        conn.close()


def get_loan_details(customer_id):
    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]

    conn = get_connection()

    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(loans)")
        cols = {r[1] for r in cursor.fetchall()}
        has_extended = "monthly_emi" in cols
        has_loan_refs = bool(
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_public_refs'"
            ).fetchone()
        )
        ref_select = "r.loan_ref," if has_loan_refs else ""
        ref_join = "LEFT JOIN loan_public_refs r ON l.loan_id = r.loan_id" if has_loan_refs else ""

        if has_extended:
            loans = conn.execute(f"""
                SELECT
                    l.loan_id,
                    {ref_select}
                    l.loan_type,
                    l.principal_amount,
                    l.interest_rate,
                    l.tenure_months,
                    l.outstanding_amount,
                    l.status,
                    l.monthly_emi,
                    l.remaining_tenure_months,
                    l.next_emi_date,
                    l.completion_date
                FROM loans l
                JOIN accounts a ON l.account_id = a.account_id
                {ref_join}
                WHERE a.customer_id = ?
                ORDER BY l.loan_id
            """, (customer_id,)).fetchall()
        else:
            loans = conn.execute(f"""
                SELECT
                    l.loan_id,
                    {ref_select}
                    l.loan_type,
                    l.principal_amount,
                    l.interest_rate,
                    l.tenure_months,
                    l.outstanding_amount,
                    l.status
                FROM loans l
                JOIN accounts a ON l.account_id = a.account_id
                {ref_join}
                WHERE a.customer_id = ?
                ORDER BY l.loan_id
            """, (customer_id,)).fetchall()

        results = []
        created_ref = False
        for row in loans:
            item = dict(row)
            if has_loan_refs and not item.get("loan_ref"):
                item["loan_ref"] = _ensure_loan_public_ref(conn, item["loan_id"])
                created_ref = True
            if item.get("monthly_emi") is None and item.get("principal_amount") and item.get("tenure_months"):
                try:
                    item["monthly_emi"] = calculate_emi(
                        float(item["principal_amount"]),
                        float(item.get("interest_rate", 0)),
                        int(item["tenure_months"]),
                    )
                except Exception:
                    item["monthly_emi"] = None
            results.append(item)
        if created_ref:
            conn.commit()
        return results
    finally:
        conn.close()


# --------------------------------------------------
# EMI CALCULATOR
# --------------------------------------------------

def calculate_emi(principal, annual_interest_rate, tenure_months):

    if principal <= 0 or tenure_months <= 0:
        raise ValueError("Principal and tenure must be positive.")

    if annual_interest_rate < 0:
        raise ValueError("Interest rate cannot be negative.")

    monthly_rate = annual_interest_rate / (12 * 100)

    if monthly_rate == 0:
        return round(principal / tenure_months, 2)

    emi = (
        principal * monthly_rate *
        (1 + monthly_rate) ** tenure_months
    ) / (
        (1 + monthly_rate) ** tenure_months - 1
    )

    return round(emi, 2)
