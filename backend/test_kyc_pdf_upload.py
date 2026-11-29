"""Strict PDF attachment rejection, safe diagnostics and category mapping."""

import hashlib
import io
import unittest
from typing import get_args

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject

from backend.kyc_test_fixtures import document_bytes
from backend.api_models import AccountApplicationDocumentType
from backend.test_account_provisioning import ProvisioningFixture
from services import account_application_service as apps
from services.kyc_document_validation import CATEGORIES


def attached_pdf(clean, *, attachment_name="fixture.txt", associated_only=False, associated=False):
    """Test-only transformation: retain pages/schema and add an attachment."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(clean)))
    writer.add_attachment(attachment_name, b"Synthetic provenance test payload; never execute or log.")
    file_spec = writer._root_object["/Names"]["/EmbeddedFiles"]["/Names"][1]
    if associated_only:
        del writer._root_object["/Names"]["/EmbeddedFiles"]
    if associated or associated_only:
        writer._root_object[NameObject("/AF")] = ArrayObject([file_spec])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class KYCPDFUploadTests(ProvisioningFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.login()
        self.ref = apps.start_application(self.arjun, "CURRENT")["application_ref"]
        apps.update_application(self.arjun, self.ref, {
            "date_of_birth": "1996-05-14", "address_line": "42 Synthetic Road", "city": "Bengaluru",
            "state": "Karnataka", "postal_code": "560038", "employment_category": "BUSINESS_OWNER",
        })

    def upload(self, content, category="AADHAAR_DEMO", media="application/pdf", filename="fixture.pdf"):
        return self.client.post(f"/api/v1/me/account-applications/{self.ref}/documents/{category}",
                                files={"file": (filename, content, media)})

    def clean(self, category="AADHAAR_DEMO", media="application/pdf", **kwargs):
        return document_bytes(self.arjun, self.ref, category, media, **kwargs)

    def test_canonical_document_types_match_service_and_api_contract(self):
        self.assertEqual(CATEGORIES, set(apps.DOCUMENT_TYPES))
        self.assertEqual(CATEGORIES, set(get_args(AccountApplicationDocumentType)))

    def test_clean_pdfs_for_all_categories_persist_without_transformation(self):
        for category in apps.DOCUMENT_TYPES:
            content = self.clean(category)
            reader = PdfReader(io.BytesIO(content))
            self.assertFalse(reader.attachments)
            self.assertNotIn("/AF", reader.trailer["/Root"])
            response = self.upload(content, category)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(apps.open_document(self.arjun, self.ref, category)[0], content)
            row = self.rows("SELECT content_sha256 FROM account_application_documents WHERE document_type = ?", (category,))[0]
            self.assertEqual(row["content_sha256"], hashlib.sha256(content).hexdigest())

    def test_embedded_files_collection_is_rejected_with_precise_reason(self):
        response = self.upload(attached_pdf(self.clean()))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["reason_code"], "PDF_EMBEDDED_FILES")
        self.assertEqual(response.json()["detail"]["pdf_structure"], "/EmbeddedFiles")
        self.assertIn("clean PDF without attachments", response.json()["detail"]["message"])
        self.assertEqual(self.rows("SELECT * FROM account_application_documents"), [])

    def test_af_associated_file_without_embedded_files_name_tree_is_rejected(self):
        content = attached_pdf(self.clean(), associated_only=True)
        reader = PdfReader(io.BytesIO(content))
        self.assertIn("/AF", reader.trailer["/Root"])
        self.assertNotIn("/EmbeddedFiles", reader.trailer["/Root"]["/Names"])
        response = self.upload(content)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["reason_code"], "PDF_ASSOCIATED_FILES")

    def test_af_key_without_a_payload_is_still_rejected(self):
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(self.clean())))
        writer._root_object[NameObject("/AF")] = ArrayObject()
        output = io.BytesIO()
        writer.write(output)
        response = self.upload(output.getvalue())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["pdf_structure"], "/AF")

    def test_content_credentials_attachment_has_no_security_exception(self):
        content = attached_pdf(self.clean(), attachment_name="Content Credentials", associated=True)
        self.assertIn("Content Credentials", PdfReader(io.BytesIO(content)).attachments)
        response = self.upload(content)
        self.assertEqual(response.status_code, 400)
        self.assertIn(response.json()["detail"]["reason_code"], {"PDF_EMBEDDED_FILES", "PDF_ASSOCIATED_FILES"})
        self.assertEqual(self.rows("SELECT * FROM account_application_documents"), [])

    def test_content_credentials_text_metadata_without_attachment_is_allowed(self):
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(self.clean())))
        writer.add_metadata({"/Title": "Content Credentials diagnostic label, not an attachment"})
        output = io.BytesIO()
        writer.write(output)
        self.assertEqual(self.upload(output.getvalue()).status_code, 200)

    def test_file_spec_attachment_outside_name_tree_is_rejected(self):
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(self.clean())))
        writer.add_attachment("fixture.txt", b"synthetic")
        spec = writer._root_object["/Names"]["/EmbeddedFiles"]["/Names"][1]
        del writer._root_object["/Names"]["/EmbeddedFiles"]
        writer._root_object[NameObject("/SyntheticFileSpec")] = spec
        output = io.BytesIO()
        writer.write(output)
        response = self.upload(output.getvalue())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["reason_code"], "PDF_FILE_SPEC_ATTACHMENT")

    def test_png_and_jpeg_fixtures_for_each_category(self):
        for category in apps.DOCUMENT_TYPES:
            for media in ("image/png", "image/jpeg"):
                content = self.clean(category, media)
                response = self.upload(content, category, media)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(apps.open_document(self.arjun, self.ref, category)[0], content)

    def test_wrong_categories_are_rejected_even_when_filename_claims_the_slot(self):
        for declared in apps.DOCUMENT_TYPES:
            for slot in apps.DOCUMENT_TYPES:
                if declared == slot:
                    continue
                for media in ("application/pdf", "image/png", "image/jpeg"):
                    response = self.upload(self.clean(declared, media), slot, media, filename=f"{slot}.pdf")
                    self.assertEqual(response.status_code, 400)
                    detail = response.json()["detail"]
                    self.assertEqual(detail["reason_code"], "CATEGORY_MISMATCH")
                    self.assertIn(declared, detail["message"])
                    self.assertIn(slot, detail["message"])
        self.assertEqual(self.rows("SELECT * FROM account_application_documents"), [])

    def test_invalid_category_schema_returns_safe_400_instead_of_server_error(self):
        response = self.upload(self.clean(overrides={"document_type": ["AADHAAR_DEMO"]}))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["reason_code"], "INVALID_SYNTHETIC_SCHEMA")

    def test_diagnostic_logs_only_fixed_reason_structure_and_type_enums(self):
        content = attached_pdf(self.clean(), attachment_name="Content Credentials")
        with self.assertLogs("backend.account_application_routes", level="WARNING") as captured:
            response = self.upload(content, filename="PRIVATE-NAME-AND-IDENTIFIER.pdf",
                                   media="application/pdf; private=DO_NOT_LOG")
        self.assertEqual(response.status_code, 400)
        log = " ".join(captured.output)
        self.assertIn("reason=PDF_EMBEDDED_FILES", log)
        self.assertIn("pdf_structure=/EmbeddedFiles", log)
        self.assertIn("document_type=AADHAAR_DEMO", log)
        self.assertIn("media_type=UNKNOWN", log)
        for forbidden in ("PRIVATE-NAME", "DO_NOT_LOG", "Content Credentials", "Synthetic provenance", self.ref, "holder_name", "%PDF", "Arjun"):
            self.assertNotIn(forbidden, log)

    def test_rejected_transformed_replacement_preserves_clean_original(self):
        original = self.clean()
        self.assertEqual(self.upload(original).status_code, 200)
        before = set(apps.DOCUMENT_ROOT.iterdir())
        transformed = attached_pdf(original, attachment_name="Content Credentials", associated=True)
        self.assertNotEqual(original, transformed)
        self.assertEqual(self.upload(transformed).status_code, 400)
        self.assertEqual(apps.open_document(self.arjun, self.ref, "AADHAAR_DEMO")[0], original)
        self.assertEqual(set(apps.DOCUMENT_ROOT.iterdir()), before)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 1)


if __name__ == "__main__":
    unittest.main()
