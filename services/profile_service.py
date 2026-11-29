"""Authenticated customer profile, contact, and residential address management."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from services.database import get_connection, verify_password
from services.principal import CustomerPrincipal

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_INDIA_PHONE_RE = re.compile(r"^(?:\+91|91|0)?([6-9]\d{9})$")
_POSTAL_IN_RE = re.compile(r"^\d{6}$")
_POSTAL_GEN_RE = re.compile(r"^[A-Za-z0-9 -]{4,12}$")


class ProfileServiceError(Exception):
    """Base error for customer profile operations."""


class ProfileNotFoundError(ProfileServiceError):
    """Raised when the authenticated customer profile does not exist."""


class ProfileValidationError(ProfileServiceError):
    """Raised when profile input validation or confirmation fails."""


class ProfileConflictError(ProfileServiceError):
    """Raised when an email update conflicts with an existing customer."""


class ProfileAuthError(ProfileServiceError):
    """Raised when step-up password verification fails."""


def _require_principal(principal: CustomerPrincipal) -> None:
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")


def _normalize_phone(raw: str) -> str:
    compact = re.sub(r"[\s\-()]+", "", str(raw or "").strip())
    match = _INDIA_PHONE_RE.fullmatch(compact)
    if not match:
        raise ProfileValidationError("Enter a valid 10-digit Indian mobile number (optionally prefixed with +91).")
    return f"+91{match.group(1)}"


def _normalize_email(raw: str) -> str:
    email = str(raw or "").strip().lower()
    if len(email) > 160 or not _EMAIL_RE.fullmatch(email):
        raise ProfileValidationError("Enter a valid email address.")
    return email


def _clean_text(raw: str | None, *, field_name: str, max_len: int, min_len: int = 0) -> str | None:
    if raw is None:
        return None
    cleaned = re.sub(r"\s+", " ", str(raw)).strip()
    if len(cleaned) < min_len:
        raise ProfileValidationError(f"{field_name} must be at least {min_len} characters.")
    if len(cleaned) > max_len:
        raise ProfileValidationError(f"{field_name} must be at most {max_len} characters.")
    return cleaned


def _project_profile(row) -> dict:
    return {
        "name": row["name"],
        "email": row["email"],
        "phone": row["phone"],
        "monthly_income": float(row["monthly_income"] or 0),
        "address_line_1": row["address_line_1"],
        "address_line_2": row["address_line_2"],
        "city": row["city"],
        "state": row["state"],
        "postal_code": row["postal_code"],
        "country": row["country"],
        "profile_updated_at": row["profile_updated_at"],
        "verification_note": (
            "Sensitive contact changes require authenticated session confirmation "
            "(and password re-verification when supplied). External SMS/email OTP is not integrated."
        ),
    }


def get_authenticated_profile(principal: CustomerPrincipal) -> dict:
    _require_principal(principal)
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT name, email, phone, monthly_income,
                   address_line_1, address_line_2, city, state, postal_code, country,
                   profile_updated_at
            FROM customers
            WHERE customer_key = ?
            """,
            (principal.customer_key,),
        ).fetchone()
        if row is None:
            raise ProfileNotFoundError("Customer profile not found.")
        return _project_profile(row)
    finally:
        conn.close()


def update_authenticated_profile(principal: CustomerPrincipal, payload: dict) -> dict:
    _require_principal(principal)
    if not isinstance(payload, dict):
        raise ProfileValidationError("Profile update payload must be a JSON object.")

    confirmed = bool(payload.get("confirmed", False))
    current_password = payload.get("current_password")

    updates: dict[str, str | None] = {}
    sensitive_contact_change = False

    if "phone" in payload and payload["phone"] is not None:
        updates["phone"] = _normalize_phone(payload["phone"])
        sensitive_contact_change = True

    if "email" in payload and payload["email"] is not None:
        updates["email"] = _normalize_email(payload["email"])
        sensitive_contact_change = True

    address_keys = ("address_line_1", "address_line_2", "city", "state", "postal_code", "country")
    has_address_update = any(k in payload for k in address_keys)
    if has_address_update:
        if "address_line_1" in payload:
            updates["address_line_1"] = _clean_text(
                payload["address_line_1"], field_name="Address line 1", max_len=160, min_len=3
            )
        if "address_line_2" in payload:
            val2 = _clean_text(payload["address_line_2"], field_name="Address line 2", max_len=160, min_len=0)
            updates["address_line_2"] = val2 or None
        if "city" in payload:
            updates["city"] = _clean_text(payload["city"], field_name="City", max_len=80, min_len=2)
        if "state" in payload:
            updates["state"] = _clean_text(payload["state"], field_name="State", max_len=80, min_len=2)
        if "country" in payload:
            updates["country"] = _clean_text(payload["country"], field_name="Country", max_len=80, min_len=2) or "India"
        if "postal_code" in payload:
            pin = _clean_text(payload["postal_code"], field_name="PIN/postal code", max_len=12, min_len=4)
            country_eff = (updates.get("country") or payload.get("country") or "India").strip().lower()
            if country_eff in {"india", "in"}:
                if not pin or not _POSTAL_IN_RE.fullmatch(pin):
                    raise ProfileValidationError("PIN code for India must be a 6-digit number.")
            elif not pin or not _POSTAL_GEN_RE.fullmatch(pin):
                raise ProfileValidationError("Enter a valid postal code (4-12 alphanumeric characters).")
            updates["postal_code"] = pin

    if not updates:
        raise ProfileValidationError("Provide at least one profile field to update.")

    if sensitive_contact_change and not confirmed:
        raise ProfileValidationError(
            "Explicit confirmation (confirmed=true) is required for phone or email updates."
        )

    conn = get_connection()
    try:
        customer = conn.execute(
            """
            SELECT customer_id, customer_key, email, phone, password_hash,
                   address_line_1, address_line_2, city, state, postal_code, country
            FROM customers
            WHERE customer_key = ?
            """,
            (principal.customer_key,),
        ).fetchone()
        if customer is None:
            raise ProfileNotFoundError("Customer profile not found.")

        verification_method = "session_only"
        if sensitive_contact_change:
            pw_hash = customer["password_hash"]
            if current_password is not None and str(current_password).strip():
                if not pw_hash or not verify_password(str(current_password), pw_hash):
                    raise ProfileAuthError("Current password verification failed.")
                verification_method = "session_password_reauth"
            else:
                verification_method = "session_and_explicit_confirmation"
        elif confirmed:
            verification_method = "session_and_explicit_confirmation"

        if "email" in updates:
            dup = conn.execute(
                """
                SELECT 1 FROM customers
                WHERE LOWER(email) = LOWER(?) AND customer_id != ?
                """,
                (updates["email"], customer["customer_id"]),
            ).fetchone()
            if dup is not None:
                raise ProfileConflictError("Email address is already associated with another customer.")

        changed_fields = [
            key for key, val in updates.items() if customer[key] != val
        ]
        now_iso = datetime.now(timezone.utc).isoformat()

        if changed_fields:
            set_clauses = ", ".join(f"{col} = ?" for col in updates)
            params = list(updates.values()) + [now_iso, customer["customer_id"]]
            conn.execute(
                f"UPDATE customers SET {set_clauses}, profile_updated_at = ? WHERE customer_id = ?",
                params,
            )
            cur = conn.execute(
                """
                INSERT INTO profile_change_audit_logs (
                    customer_id, customer_key, action, changed_fields,
                    verification_method, session_id, created_at
                )
                VALUES (?, ?, 'PROFILE_UPDATE', ?, ?, ?, ?)
                """,
                (
                    customer["customer_id"],
                    principal.customer_key,
                    json.dumps(changed_fields),
                    verification_method,
                    str(principal.session_id),
                    now_iso,
                ),
            )
            audit_id = int(cur.lastrowid)
            conn.commit()
        else:
            audit_id = None

        refreshed = conn.execute(
            """
            SELECT name, email, phone, monthly_income,
                   address_line_1, address_line_2, city, state, postal_code, country,
                   profile_updated_at
            FROM customers
            WHERE customer_id = ?
            """,
            (customer["customer_id"],),
        ).fetchone()
        result = _project_profile(refreshed)
        result["changed_fields"] = changed_fields
        result["verification_method"] = verification_method
        if audit_id is not None:
            result["audit_id"] = audit_id
        return result
    finally:
        conn.close()


def list_profile_audit_events(principal: CustomerPrincipal, limit: int = 20) -> list[dict]:
    _require_principal(principal)
    limit = max(1, min(int(limit), 50))
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT audit_id, action, changed_fields, verification_method, created_at
            FROM profile_change_audit_logs
            WHERE customer_key = ?
            ORDER BY audit_id DESC
            LIMIT ?
            """,
            (principal.customer_key, limit),
        ).fetchall()
        events = []
        for row in rows:
            events.append({
                "audit_id": int(row["audit_id"]),
                "action": row["action"],
                "changed_fields": json.loads(row["changed_fields"]),
                "verification_method": row["verification_method"],
                "created_at": row["created_at"],
            })
        return events
    finally:
        conn.close()
