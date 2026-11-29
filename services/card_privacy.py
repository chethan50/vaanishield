"""Pure text redaction shared by assistant boundaries and conversation display."""
import re

CARD_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,19}(?!\d)")
SECRET = re.compile(
    r"\b(?:pin|cvv|otp)\b\s*(?:is|:|=)?\s*\d{3,8}\b|"
    r"\b(?:password|passcode)\b\s*(?:is|:|=)\s*\S+", re.I,
)
OPAQUE_REFERENCE = re.compile(
    r"(\b(?:VSA-[A-F0-9]{16}|VSC-[A-F0-9]{24}|CIR-[A-F0-9]{24}|CRR-[A-F0-9]{24}|VS-[A-F0-9]{32}|INV-[A-F0-9]{32}|TR-[A-F0-9]{48})\b|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)", re.I,
)


def has_card_number(text):
    return bool(CARD_NUMBER.search(OPAQUE_REFERENCE.sub("", str(text or ""))))


def redact_card_text(text):
    raw=str(text or "")
    labeled=re.search(r"delivery\s+address\s*:\s*([^;\n]*)",raw,re.I)
    spoken=re.search(r"^\s*(?:my\s+)?delivery\s+address\s+is\s+(.+)",raw,re.I)
    if (labeled and labeled.group(1).strip() not in {"...","…"}) or spoken:
        return "[Delivery address details omitted from chat/model context]"
    parts = OPAQUE_REFERENCE.split(str(text or ""))
    return "".join(part if index % 2 else SECRET.sub("[credential omitted]",
        CARD_NUMBER.sub("[card number omitted]", part)) for index, part in enumerate(parts))
