"""Local KYC content checks and plainly labelled synthetic workflow fixtures.

No OCR/vision/LLM provider is called here. Format or synthetic-schema validation
does not establish identity. Real verification requires a separately authorized
adapter; unverified real documents never satisfy demo submission requirements.
"""

from datetime import date, datetime, timezone
import io
import json
import re
import unicodedata
import warnings
from typing import Protocol

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


SCHEMA = "vaanishield.synthetic.kyc.v1"
BEGIN = "BEGIN VAANISHIELD KYC JSON"
END = "END VAANISHIELD KYC JSON"
CATEGORIES = {"AADHAAR_DEMO", "PAN_DEMO", "ADDRESS_PROOF_DEMO"}
EXTENDED_CATEGORIES = {
    "PASSPORT_DEMO",
    "DRIVING_LICENCE_DEMO",
    "VOTER_ID_DEMO",
    "NREGA_JOB_CARD_DEMO",
    "NPR_LETTER_DEMO",
    "FORM60_DEMO",
    "PHOTOGRAPH_DEMO",
    "EMPLOYMENT_PROOF_DEMO",
    "BUSINESS_REG_DEMO",
}
ALL_CATEGORIES = CATEGORIES | EXTENDED_CATEGORIES
ADDRESS_FIELDS = ("address_line", "city", "state", "postal_code")
FIELDS = {
    "schema",
    "synthetic",
    "document_type",
    "holder_name",
    "date_of_birth",
    "pan_identifier",
    "aadhaar_identifier",
    "ovd_identifier",
    "proof_type",
    "issue_date",
    "expiry_date",
    "employer_name",
    "business_name",
    *ADDRESS_FIELDS,
}


class KYCContentError(ValueError):
    def __init__(self, code, message, *, reason_code=None, pdf_structure=None):
        self.code = code
        self.reason_code = reason_code or code
        self.pdf_structure = pdf_structure
        super().__init__(message)


class AuthorizedVerificationAdapter(Protocol):
    """Server-only extension point; must enforce consent, ownership and authority.

    This task installs no adapter. A future integration must independently verify
    identity and return a decision bound to owner, category and content hash.
    Never implement this with a general-purpose LLM or an OCR-only decision.
    """

    def verify(self, *, customer_key: str, document_type: str, content: bytes) -> dict: ...


def _normalized(value):
    # Keep Indic vowel/combining marks: removing all non-word characters can
    # make different Hindi/Kannada names compare equal.
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s,./#'’\-]+", "", text)


def _safe_pdf(content):
    try:
        reader = PdfReader(io.BytesIO(content), strict=True)
        if reader.is_encrypted:
            raise KYCContentError("UNSAFE_DOCUMENT", "Encrypted PDFs are not accepted. Use an unencrypted PDF.", reason_code="PDF_ENCRYPTED")
        if not 1 <= len(reader.pages) <= 10:
            raise KYCContentError("UNSAFE_DOCUMENT", "Use a PDF with 1 to 10 pages.", reason_code="PDF_PAGE_COUNT")
        seen = set()
        forbidden = {"/JS", "/JavaScript", "/Launch", "/EmbeddedFiles", "/OpenAction", "/AA", "/RichMedia", "/XFA", "/SubmitForm", "/GoToR", "/ImportData"}

        def inspect(value):
            if hasattr(value, "idnum"):
                marker = (value.idnum, value.generation)
                if marker in seen:
                    return
                seen.add(marker)
                if len(seen) > 10000:
                    raise KYCContentError("UNSAFE_DOCUMENT", "The PDF structure is too complex.", reason_code="PDF_STRUCTURE_LIMIT")
                value = value.get_object()
            if isinstance(value, dict):
                # Associated files can exist without the EmbeddedFiles name tree.
                # Reject every attachment channel, including provenance payloads;
                # attachment names never grant an exception to this policy.
                for structure, reason in (("/EmbeddedFiles", "PDF_EMBEDDED_FILES"),
                                          ("/AF", "PDF_ASSOCIATED_FILES"), ("/EF", "PDF_FILE_SPEC_ATTACHMENT")):
                    if structure in value:
                        raise KYCContentError(
                            "UNSAFE_DOCUMENT",
                            f"PDF attachments ({structure}) are not accepted, including Content Credentials attachments. "
                            "Use the built-in synthetic sample or a clean PDF without attachments.",
                            reason_code=reason, pdf_structure=structure,
                        )
                if value.get("/Type") == "/EmbeddedFile":
                    raise KYCContentError("UNSAFE_DOCUMENT", "Embedded PDF file streams are not accepted. Use a clean PDF without attachments.",
                                          reason_code="PDF_EMBEDDED_FILE_STREAM", pdf_structure="/EmbeddedFile")
                if forbidden.intersection(value):
                    structure = sorted(forbidden.intersection(value))[0]
                    raise KYCContentError("UNSAFE_DOCUMENT", "Active PDF content or embedded files are not accepted.",
                                          reason_code="PDF_ACTIVE_CONTENT", pdf_structure=structure)
                for child in value.values():
                    inspect(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    inspect(child)

        inspect(reader.trailer)
        # The existing document architecture also uses pypdf for local PDF text
        # extraction. Do not call its image path, which may invoke remote OCR.
        return "\n".join((page.extract_text() or "")[:20000] for page in reader.pages)
    except KYCContentError:
        raise
    except Exception:
        raise KYCContentError("INVALID_FILE_CONTENT", "The PDF cannot be read safely. Upload a complete, valid PDF.", reason_code="PDF_PARSE_ERROR") from None


def _image_payload(content, media_type):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                expected = "PNG" if media_type == "image/png" else "JPEG"
                if image.format != expected or image.width * image.height > 12000000:
                    raise KYCContentError("INVALID_FILE_CONTENT", "Use a valid PNG/JPEG no larger than 12 megapixels.")
                payload = image.info.get("vaanishield_kyc_v1")
                if payload is None and expected == "JPEG":
                    payload = image.getexif().get(0x9286)
                    if isinstance(payload, bytes):
                        payload = payload.removeprefix(b"ASCII\x00\x00\x00").decode("ascii")
                image.verify()
        return payload
    except KYCContentError:
        raise
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise KYCContentError("INVALID_FILE_CONTENT", "The image is corrupt, incomplete or unsafe.") from None


def _validate_photograph(content, media_type):
    if media_type not in {"image/png", "image/jpeg"}:
        raise KYCContentError(
            "UNSUPPORTED_MEDIA_TYPE",
            "Applicant photograph must be uploaded as PNG or JPEG.",
        )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                expected = "PNG" if media_type == "image/png" else "JPEG"
                if image.format != expected or image.width * image.height > 12000000:
                    raise KYCContentError(
                        "INVALID_FILE_CONTENT",
                        "Use a valid PNG/JPEG photograph no larger than 12 megapixels.",
                    )
                width, height = image.size
                if width < 80 or height < 80:
                    raise KYCContentError(
                        "IMAGE_TOO_SMALL",
                        "Photograph dimensions must be at least 80x80 pixels.",
                    )
                image.verify()
        return {
            "validation_status": "LOCALLY_VALIDATED",
            "verification_status": "PENDING_EXTERNAL_VERIFICATION",
            "eligible_for_demo": True,
            "validation_method": "LOCAL_IMAGE_INSPECTION",
            "validation_message": "Applicant photograph format and dimensions validated locally.",
        }
    except KYCContentError:
        raise
    except (
        OSError,
        ValueError,
        SyntaxError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise KYCContentError(
            "INVALID_FILE_CONTENT", "The photograph image is corrupt, incomplete or unsafe."
        ) from None


def validate_document(content, media_type, category, application, *, max_address_age_days=60):
    """Return only sanitized status metadata; extracted personal fields stay local."""
    if category not in ALL_CATEGORIES:
        raise KYCContentError("CATEGORY_MISMATCH", "Choose a supported document category.")
    if category == "PHOTOGRAPH_DEMO":
        return _validate_photograph(content, media_type)
    if media_type == "application/pdf":
        text = _safe_pdf(content)
        match = re.search(re.escape(BEGIN) + r"\s*(.*?)\s*" + re.escape(END), text, re.S)
        payload_text = match.group(1) if match else None
    else:
        text = ""
        payload_text = _image_payload(content, media_type)
    if not payload_text:
        # Local structural/category recognition is not an identity decision.
        patterns = {
            "AADHAAR_DEMO": r"\baadh?aar\b",
            "PASSPORT_DEMO": r"\bpassport\b",
            "DRIVING_LICENCE_DEMO": r"\bdriving\s+licen[cs]e\b",
            "VOTER_ID_DEMO": r"\bvoter|elector\b",
            "NREGA_JOB_CARD_DEMO": r"\bnrega|mgnrega\b",
            "NPR_LETTER_DEMO": r"\bnpr\b",
            "PAN_DEMO": r"\b(?:permanent account number|income tax|pan card)\b",
            "FORM60_DEMO": r"\bform\s*60\b",
            "ADDRESS_PROOF_DEMO": r"\b(?:utility bill|bank statement|rental agreement|address proof|municipal)\b",
            "EMPLOYMENT_PROOF_DEMO": r"\b(?:salary slip|employment letter|payslip|offer letter)\b",
            "BUSINESS_REG_DEMO": r"\b(?:gst|udyam|shop act|incorporation|business registration)\b",
        }
        pattern = patterns.get(category)
        if text and pattern and re.search(pattern, text, re.I):
            if category == "PAN_DEMO" and not re.search(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", text):
                raise KYCContentError("INVALID_PAN_FORMAT", "The document does not contain a valid PAN identifier format.")
            return {"validation_status": "FORMAT_VALIDATED", "verification_status": "PENDING_VERIFICATION",
                    "eligible_for_demo": False, "validation_method": "LOCAL_STRUCTURE_ONLY",
                    "validation_message": "Identity verification requires a separately authorized integration; local extraction is not verification."}
        raise KYCContentError("CATEGORY_UNRECOGNIZED", "Document content does not establish this category. Use a labelled VaaniShield synthetic fixture; real identity images require an authorized verification integration.")
    try:
        data = json.loads(payload_text)
    except (ValueError, TypeError):
        raise KYCContentError("INVALID_SYNTHETIC_SCHEMA", "The synthetic document schema is invalid.") from None
    if (not isinstance(data, dict) or set(data) - FIELDS or data.get("schema") != SCHEMA
            or data.get("synthetic") is not True or not isinstance(data.get("document_type"), str)
            or data.get("document_type") not in ALL_CATEGORIES):
        raise KYCContentError("INVALID_SYNTHETIC_SCHEMA", "The document does not declare a supported VaaniShield synthetic category/schema.")
    if data["document_type"] != category:
        # Both values are canonical enums, never a raw filename or personal field.
        raise KYCContentError("CATEGORY_MISMATCH", f"This fixture declares {data['document_type']}, but the selected upload category is {category}. Choose the matching document category.")
    if any(not isinstance(value, str) or len(value) > 200 for key, value in data.items() if key != "synthetic"):
        raise KYCContentError("INVALID_SYNTHETIC_SCHEMA", "Synthetic document fields must be bounded text values.")
    if not 2 <= len(data.get("holder_name", "")) <= 80:
        raise KYCContentError("HOLDER_NAME_REQUIRED", "The synthetic document must identify its test holder.")
    if _normalized(data["holder_name"]) != _normalized(application["full_name"]):
        raise KYCContentError("HOLDER_MISMATCH", "Document holder does not match the application. Confirm the applicant details or upload the matching document.")
    if data.get("date_of_birth") and application.get("date_of_birth") and data["date_of_birth"] != application["date_of_birth"]:
        raise KYCContentError("DETAIL_MISMATCH", "Document date of birth conflicts with the application. Check the details before continuing.")
    today = datetime.now(timezone.utc).date()
    if data.get("expiry_date"):
        try:
            exp_date = date.fromisoformat(str(data["expiry_date"])[:10])
        except ValueError:
            raise KYCContentError("INVALID_DATE", "Document expiry_date must be YYYY-MM-DD.") from None
        if exp_date < today:
            raise KYCContentError("DOCUMENT_EXPIRED", "Uploaded document has expired. Provide an unexpired document.")
    if "pan_identifier" in data and (category != "PAN_DEMO" or not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", data["pan_identifier"])):
        raise KYCContentError("INVALID_PAN_FORMAT", "PAN identifier must match five uppercase letters, four digits and one uppercase letter.")
    if "aadhaar_identifier" in data and (category != "AADHAAR_DEMO" or not re.fullmatch(r"[2-9][0-9]{11}", data["aadhaar_identifier"])):
        raise KYCContentError("INVALID_AADHAAR_FORMAT", "A supplied Aadhaar identifier has an invalid format; no government verification is performed.")
    if category == "ADDRESS_PROOF_DEMO":
        supported_proof_types = {
            "UTILITY_BILL_DEMO",
            "BANK_STATEMENT_DEMO",
            "RENT_AGREEMENT_DEMO",
            "MUNICIPAL_TAX_RECEIPT_DEMO",
            "EMPLOYER_ACCOMMODATION_LETTER_DEMO",
            "ADDRESS_DECLARATION_DEMO",
        }
        if data.get("proof_type") not in supported_proof_types:
            raise KYCContentError("ADDRESS_PROOF_TYPE", "Choose a supported synthetic address-proof type.")
        if data.get("issue_date"):
            try:
                issued = date.fromisoformat(str(data["issue_date"])[:10])
            except ValueError:
                raise KYCContentError("INVALID_DATE", "Address proof issue_date must be YYYY-MM-DD.") from None
            age_days = (today - issued).days
            if age_days > max_address_age_days:
                raise KYCContentError(
                    "ADDRESS_PROOF_EXPIRED",
                    f"Address proof is {age_days} days old and exceeds the {max_address_age_days}-day validity limit.",
                )
        if any(not data.get(field) for field in ADDRESS_FIELDS) or not re.fullmatch(r"[1-9][0-9]{5}", data["postal_code"]):
            raise KYCContentError("ADDRESS_REQUIRED", "Address proof must contain street, city, state and a valid PIN code.")
        for field in ADDRESS_FIELDS:
            if application.get(field) and _normalized(application[field]) != _normalized(data[field]):
                raise KYCContentError("ADDRESS_MISMATCH", f"Address proof conflicts with the application field {field}. Confirm the address before continuing.")
    identifier = data.get("pan_identifier") or data.get("aadhaar_identifier") or data.get("ovd_identifier")
    return {"validation_status": "FORMAT_VALIDATED", "verification_status": "NOT_VERIFIED",
            "eligible_for_demo": True, "validation_method": "SYNTHETIC_SCHEMA_V1",
            "masked_identifier": "••••" + identifier[-4:] if identifier else None,
            "issue_date": data.get("issue_date"),
            "expiry_date": data.get("expiry_date"),
            "validation_message": "Synthetic category and field checks passed. This is not identity or government verification."}


def synthetic_payload(category, fields):
    """Plain test data, with no government logos, credentials or card imitation."""
    if category not in ALL_CATEGORIES:
        raise KYCContentError("CATEGORY_MISMATCH", "Choose a supported document category.")
    data = {"schema": SCHEMA, "synthetic": True, "document_type": category,
            "holder_name": fields.get("full_name") or "Synthetic Test Holder"}
    if fields.get("date_of_birth"):
        data["date_of_birth"] = fields["date_of_birth"]
    if category == "ADDRESS_PROOF_DEMO":
        data["proof_type"] = "ADDRESS_DECLARATION_DEMO"
        for field in ADDRESS_FIELDS:
            data[field] = fields.get(field) or ""
    return data


def synthetic_pdf(category, fields, *, overrides=None):
    """Generate a readable diagnostic PDF, explicitly NOT an identity document."""
    data = synthetic_payload(category, fields)
    data.update(overrides or {})
    lines = ["VaaniShield SYNTHETIC WORKFLOW TEST DATA", "NOT AN IDENTITY DOCUMENT - NO GOVERNMENT VERIFICATION", BEGIN,
             *json.dumps(data, ensure_ascii=True, indent=2).splitlines(), END]
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    commands = ["BT /F1 8 Tf 35 755 Td 12 TL"]
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj T*")
    commands.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
