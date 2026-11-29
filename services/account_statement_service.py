"""Read-only account statement generation in CSV and PDF formats."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from services.banking_service import (
    AccountNotFoundError,
    get_account_detail,
    get_customer_profile,
    get_customer_profile_by_reference,
    resolve_customer_account_conn,
)
from services.database import get_connection
from services.principal import CustomerPrincipal

STATEMENT_TOKEN_TTL_SECONDS = 600


class StatementTokenError(Exception):
    """Raised when a statement download token is expired or already consumed."""

    def __init__(self, message: str, *, status_code: int = 410):
        super().__init__(message)
        self.status_code = status_code

IST = timezone(timedelta(hours=5, minutes=30))
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _mask_account_number(value: str | None) -> str:
    raw = str(value or "")
    return f"••••{raw[-4:]}" if raw else ""


def _mask_account_number_ascii(value: str | None) -> str:
    raw = str(value or "")
    return f"****{raw[-4:]}" if raw else ""


def _money_str(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")


def _parse_decimal_amount(raw) -> Decimal:
    try:
        amount = Decimal(str(raw))
        if not amount.is_finite():
            return Decimal("0.00")
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def _ist_date_and_display(raw) -> tuple[date, str]:
    text = str(raw or "").strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            ist_dt = parsed.astimezone(IST)
            return ist_dt.date(), ist_dt.strftime("%Y-%m-%d %H:%M IST")
        return parsed.date(), parsed.strftime("%Y-%m-%d %H:%M (un-zoned)")
    except ValueError:
        # Fallback for YYYY-MM-DD strings
        day = date.fromisoformat(text[:10])
        return day, text[:10]


def _is_reversal(row: dict) -> bool:
    status_u = str(row.get("status") or "").strip().upper()
    cat_u = str(row.get("category") or "").strip().upper()
    desc = str(row.get("description") or "")
    return (
        status_u in {"REVERSED", "REVERSAL"}
        or cat_u == "REVERSAL"
        or bool(re.match(r"^\s*(?:reversal|reversed)\b", desc, re.IGNORECASE))
    )


def _csv_safe(value: object) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _pdf_escape(text: str) -> str:
    # Keep clean printable ASCII for Helvetica Type1 encoding
    cleaned = text.replace("\u20b9", "INR ").encode("ascii", errors="replace").decode("ascii")
    return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_pdf_document(pages_lines: list[list[tuple[str, int, int, int, bool]]]) -> bytes:
    """Build a valid multi-page PDF 1.4 document with Helvetica / Helvetica-Bold."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")    # placeholder 2
    font_regular_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font_bold_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    page_ids: list[int] = []
    for lines in pages_lines:
        stream_parts = ["BT"]
        for text, x, y, size, bold in lines:
            font_ref = "/F2" if bold else "/F1"
            escaped = _pdf_escape(text)
            stream_parts.append(f"{font_ref} {size} Tf 1 0 0 1 {x} {y} Tm ({escaped}) Tj")
        stream_parts.append("ET")
        stream_bytes = "\n".join(stream_parts).encode("ascii")
        content_id = add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        page_id = add_obj(
            (
                f"<< /Type /Page /Parent {pages_id} 0 R "
                f"/MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 {font_regular_id} 0 R /F2 {font_bold_id} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("ascii"))
        buf.write(obj)
        buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buf.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.write(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return buf.getvalue()


def _truncate(text: str | None, max_len: int) -> str:
    raw = str(text or "").strip()
    if len(raw) <= max_len:
        return raw
    return raw[: max(0, max_len - 3)] + "..."


def _render_statement_pdf(
    *,
    customer_name: str,
    account: dict,
    rows: list[dict],
    totals: dict[str, Decimal],
    start_date: date | None,
    end_date: date | None,
    generated_at: datetime,
) -> bytes:
    masked_ascii = _mask_account_number_ascii(account.get("account_number"))
    period_label = (
        f"{start_date.isoformat()} to {end_date.isoformat()} (IST)"
        if start_date and end_date
        else "All recorded dates"
    )
    balance_str = _money_str(_parse_decimal_amount(account.get("balance", 0)))

    def make_header(page_num: int, total_pages: int) -> list[tuple[str, int, int, int, bool]]:
        lines: list[tuple[str, int, int, int, bool]] = [
            ("VaaniShield Account Statement (Synthetic Record)", 40, 756, 14, True),
            (f"Page {page_num} of {total_pages}", 505, 756, 9, False),
            (f"Account Holder: {customer_name}", 40, 734, 10, False),
            (f"Account Ref: {account['account_ref']}", 310, 734, 10, False),
            (f"Account Type: {account.get('account_type', '')}  |  Number: {masked_ascii}", 40, 719, 10, False),
            (f"Status: {account.get('status', '')}  |  Balance: INR {balance_str}", 310, 719, 10, False),
            (f"Statement Period: {period_label}", 40, 704, 9, False),
            (f"Generated: {generated_at.astimezone(IST).strftime('%Y-%m-%d %H:%M IST')}", 310, 704, 9, False),
        ]
        if page_num == 1:
            lines.extend([
                (
                    f"Successful Debits: INR {_money_str(totals['debits'])}   "
                    f"Successful Credits: INR {_money_str(totals['credits'])}   "
                    f"Net Movement: INR {_money_str(totals['net'])}",
                    40, 684, 9, True,
                ),
                ("Date (IST)       Type    Status    Amount (INR)   Merchant / Description          Category / Rail", 40, 662, 8, True),
            ])
        else:
            lines.append(
                ("Date (IST)       Type    Status    Amount (INR)   Merchant / Description          Category / Rail", 40, 682, 8, True)
            )
        return lines

    footer_text = "Synthetic banking statement. Unavailable payment-rail/RRN/UTR metadata is labeled UNKNOWN and never fabricated."

    if not rows:
        page1 = make_header(1, 1)
        page1.append(("No recorded transactions found for the selected account and period.", 40, 636, 10, False))
        page1.append((footer_text, 40, 34, 8, False))
        return _build_pdf_document([page1])

    # Paginate rows: 38 rows on page 1, 40 rows on subsequent pages
    chunks: list[list[dict]] = []
    idx = 0
    chunks.append(rows[idx : idx + 38])
    idx += 38
    while idx < len(rows):
        chunks.append(rows[idx : idx + 40])
        idx += 40

    total_pages = len(chunks)
    pages_lines: list[list[tuple[str, int, int, int, bool]]] = []
    for p_idx, chunk in enumerate(chunks, start=1):
        lines = make_header(p_idx, total_pages)
        y = 646 if p_idx == 1 else 666
        for row in chunk:
            ist_date_str = row["ist_date"]
            tx_type = _truncate(row["transaction_type"], 6).ljust(6)
            status = _truncate(row["status"], 8).ljust(8)
            amt = row["amount_str"].rjust(11)
            desc = _truncate(row.get("merchant") or row.get("description") or "-", 28).ljust(28)
            cat_rail = _truncate(f"{row.get('category') or '-'} / {row.get('payment_method') or 'UNKNOWN'}", 22)
            line_text = f"{ist_date_str}  {tx_type}  {status}  {amt}   {desc}  {cat_rail}"
            lines.append((line_text, 40, y, 8, False))
            y -= 15
        lines.append((footer_text, 40, 34, 8, False))
        pages_lines.append(lines)

    return _build_pdf_document(pages_lines)


def _render_statement_csv(*, account: dict, rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([
        "transaction_date",
        "ist_date",
        "account_ref",
        "account_number_masked",
        "account_type",
        "reference_id",
        "transaction_type",
        "amount_inr",
        "status",
        "merchant",
        "category",
        "payment_method",
        "description",
    ])
    masked = _mask_account_number(account.get("account_number"))
    for row in rows:
        writer.writerow([
            _csv_safe(row.get("transaction_date")),
            _csv_safe(row.get("ist_date")),
            _csv_safe(account.get("account_ref")),
            _csv_safe(masked),
            _csv_safe(account.get("account_type")),
            _csv_safe(row.get("reference_id") or ""),
            _csv_safe(row.get("transaction_type")),
            row.get("amount_str"),
            _csv_safe(row.get("status")),
            _csv_safe(row.get("merchant") or ""),
            _csv_safe(row.get("category") or ""),
            _csv_safe(row.get("payment_method") or "UNKNOWN"),
            _csv_safe(row.get("description") or ""),
        ])
    return buf.getvalue().encode("utf-8")


def generate_account_statement(
    customer_id,
    account_ref: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    output_format: str = "csv",
) -> tuple[bytes, str, str]:
    """Generate an owner-scoped CSV or PDF account statement."""
    fmt = str(output_format or "").strip().lower()
    if fmt not in {"csv", "pdf"}:
        raise ValueError("Statement format must be 'csv' or 'pdf'.")
    if (start_date is None) != (end_date is None):
        raise ValueError("start_date and end_date must be provided together.")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start_date cannot exceed end_date.")

    profile = get_customer_profile_by_reference(customer_id)
    if profile:
        customer_id = profile["customer_id"]
    else:
        profile = get_customer_profile(customer_id)
    if profile is None:
        raise AccountNotFoundError("Account not found.")

    conn = get_connection()
    try:
        account = resolve_customer_account_conn(conn, customer_id, account_ref)
        if conn.in_transaction:
            conn.commit()
        if account is None:
            raise AccountNotFoundError("Account not found.")

        raw_rows = conn.execute(
            """
            SELECT t.transaction_id, t.transaction_type, t.amount, t.merchant,
                   t.category, t.status, t.reference_id, t.transaction_date,
                   t.description,
                   COALESCE(pm.payment_method, 'UNKNOWN') AS payment_method
            FROM transactions t
            LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id
            WHERE t.account_id = ?
            ORDER BY t.transaction_date DESC, t.transaction_id DESC
            """,
            (account["account_id"],),
        ).fetchall()
    finally:
        conn.close()

    filtered_rows: list[dict] = []
    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")

    for raw in raw_rows:
        row = dict(raw)
        try:
            ist_day, _ = _ist_date_and_display(row.get("transaction_date"))
        except ValueError:
            continue
        if start_date is not None and end_date is not None:
            if not (start_date <= ist_day <= end_date):
                continue

        amt = _parse_decimal_amount(row.get("amount"))
        row["ist_date"] = ist_day.isoformat()
        row["amount_str"] = _money_str(amt)
        filtered_rows.append(row)

        tx_type = str(row.get("transaction_type") or "").upper()
        status_u = str(row.get("status") or "").upper()
        if status_u == "SUCCESS" and not _is_reversal(row):
            if tx_type == "DEBIT":
                total_debits += amt
            elif tx_type == "CREDIT":
                total_credits += amt

    totals = {
        "debits": total_debits,
        "credits": total_credits,
        "net": total_credits - total_debits,
    }

    safe_ref = _SAFE_FILENAME_RE.sub("", account["account_ref"])
    period_suffix = (
        f"{start_date.isoformat()}_{end_date.isoformat()}"
        if start_date and end_date
        else "all_dates"
    )
    filename = f"vaanishield_statement_{safe_ref}_{period_suffix}.{fmt}"

    if fmt == "csv":
        content = _render_statement_csv(account=account, rows=filtered_rows)
        return content, "text/csv; charset=utf-8", filename

    content = _render_statement_pdf(
        customer_name=str(profile.get("name") or "Customer"),
        account=account,
        rows=filtered_rows,
        totals=totals,
        start_date=start_date,
        end_date=end_date,
        generated_at=datetime.now(timezone.utc),
    )
    return content, "application/pdf", filename


def create_statement_download_token(
    principal: CustomerPrincipal,
    conversation_id: str,
    account_ref: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    output_format: str = "csv",
) -> dict:
    """Generate a statement and bind a short-lived, single-use download token to ``principal``."""
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")

    profile = get_customer_profile_by_reference(principal.customer_key)
    if profile is None:
        raise AccountNotFoundError("Account not found.")
    customer_id = profile["customer_id"]

    account = get_account_detail(customer_id, account_ref)
    if account is None:
        raise AccountNotFoundError("Account not found.")

    content, media_type, filename = generate_account_statement(
        customer_id,
        account_ref,
        start_date=start_date,
        end_date=end_date,
        output_format=output_format,
    )

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=STATEMENT_TOKEN_TTL_SECONDS)
    token = f"VSDL-{secrets.token_urlsafe(24)}"
    content_sha256 = hashlib.sha256(content).hexdigest()
    fmt = str(output_format or "csv").strip().lower()

    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO statement_download_tokens (
                token, customer_key, conversation_id, account_ref,
                start_date, end_date, output_format, filename, media_type,
                content_sha256, created_at, expires_at, used_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                token,
                principal.customer_key,
                str(conversation_id),
                account_ref,
                start_date.isoformat() if start_date else None,
                end_date.isoformat() if end_date else None,
                fmt,
                filename,
                media_type,
                content_sha256,
                now.isoformat(),
                expires_at.isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "download_token": token,
        "download_path": f"/api/v1/me/accounts/statements/downloads/{token}",
        "filename": filename,
        "media_type": media_type,
        "account_ref": account["account_ref"],
        "account_number": _mask_account_number(account.get("account_number")),
        "account_type": account.get("account_type"),
        "start_date": start_date.isoformat() if start_date else None,
        "end_date": end_date.isoformat() if end_date else None,
        "format": fmt,
        "expires_at": expires_at.isoformat(),
        "byte_length": len(content),
    }


def consume_statement_download_token(
    principal: CustomerPrincipal,
    download_token: str,
) -> tuple[bytes, str, str]:
    """Validate ownership, expiry, and single-use semantics, then return statement bytes."""
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")
    if not isinstance(download_token, str) or not download_token.startswith("VSDL-"):
        raise AccountNotFoundError("Statement download not found.")

    profile = get_customer_profile_by_reference(principal.customer_key)
    if profile is None:
        raise AccountNotFoundError("Statement download not found.")

    now = datetime.now(timezone.utc)
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT token, customer_key, account_ref, start_date, end_date,
                   output_format, expires_at, used_at
            FROM statement_download_tokens
            WHERE token = ? AND customer_key = ?
            """,
            (download_token.strip(), principal.customer_key),
        ).fetchone()
        if row is None:
            raise AccountNotFoundError("Statement download not found.")
        if row["used_at"] is not None:
            raise StatementTokenError(
                "This statement download link has already been used. Request a new statement in chat.",
                status_code=410,
            )
        if datetime.fromisoformat(row["expires_at"]) <= now:
            raise StatementTokenError(
                "This statement download link has expired. Request a new statement in chat.",
                status_code=410,
            )

        cur = conn.execute(
            """
            UPDATE statement_download_tokens
            SET used_at = ?
            WHERE token = ? AND customer_key = ? AND used_at IS NULL
            """,
            (now.isoformat(), download_token.strip(), principal.customer_key),
        )
        if cur.rowcount != 1:
            raise StatementTokenError(
                "This statement download link has already been used.",
                status_code=410,
            )
        conn.commit()
    finally:
        conn.close()

    start_d = date.fromisoformat(row["start_date"]) if row["start_date"] else None
    end_d = date.fromisoformat(row["end_date"]) if row["end_date"] else None
    return generate_account_statement(
        profile["customer_id"],
        row["account_ref"],
        start_date=start_d,
        end_date=end_d,
        output_format=row["output_format"],
    )

