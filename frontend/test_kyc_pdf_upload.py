"""Built-in samples use the upload validator; UI preserves its safe errors."""

from datetime import datetime, timezone
import io
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from backend.kyc_test_fixtures import document_bytes
from backend.test_account_provisioning import ProvisioningFixture
from backend.test_kyc_pdf_upload import attached_pdf
from frontend.api_client import VaaniShieldAPI
from frontend.components.account_application_chat import render_kyc_upload
from services import account_application_service as apps


class KYCPDFUploadUITests(ProvisioningFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.login()
        self.ref = apps.start_application(self.arjun, "CURRENT")["application_ref"]
        apps.update_application(self.arjun, self.ref, {
            "date_of_birth": "1996-05-14", "address_line": "42 Synthetic Road", "city": "Bengaluru",
            "state": "Karnataka", "postal_code": "560038", "employment_category": "BUSINESS_OWNER",
        })
        self.api = VaaniShieldAPI("http://testserver", session=self.client)

    def app(self):
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        for key, value in {"api_client": self.api, "authenticated": True,
                           "customer": {"customer_key": "demo-arjun", "display_name": "Arjun"},
                           "session_validated_at": datetime.now(timezone.utc), "main_feature": "Account Opening Assistant",
                           "subfeature_account_opening_assistant": "KYC Documents"}.items():
            at.session_state[key] = value
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        return at

    def test_each_built_in_sample_posts_matching_clean_bytes_through_same_validator(self):
        at = self.app()
        with patch.object(self.api, "upload_account_application_document", wraps=self.api.upload_account_application_document) as upload:
            for category in apps.DOCUMENT_TYPES:
                at.button(key=f"kyc-sample-btn-{category}").click().run(timeout=30)
                self.assertFalse(at.exception, str(at.exception))
                reference, slot, content, media = upload.call_args.args
                self.assertEqual((reference, slot, media), (self.ref, category, "application/pdf"))
                reader = PdfReader(io.BytesIO(content))
                self.assertFalse(reader.attachments)
                self.assertNotIn("/AF", reader.trailer["/Root"])
                self.assertEqual(apps.open_document(self.arjun, self.ref, category)[0], content)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 3)

    def test_synthetic_sample_does_not_bypass_validator_when_bytes_have_attachment(self):
        at = self.app()
        transformed = attached_pdf(document_bytes(self.arjun, self.ref, "AADHAAR_DEMO"), attachment_name="Content Credentials")
        with patch("frontend.pages.account_opening._synthetic_demo_pdf_bytes", return_value=transformed):
            at.button(key="kyc-sample-btn-AADHAAR_DEMO").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("PDF attachments (/EmbeddedFiles)" in item.value for item in at.error))
        self.assertEqual(self.rows("SELECT * FROM account_application_documents"), [])
        self.assertFalse(at.success)

    def test_chat_error_displays_actual_safe_backend_rejection_reason(self):
        application = self.api.get_account_application(self.ref)
        file = io.BytesIO(attached_pdf(document_bytes(self.arjun, self.ref, "AADHAAR_DEMO")))
        file.type = "application/pdf"
        st = MagicMock()
        st.selectbox.return_value = "AADHAAR_DEMO"
        st.file_uploader.return_value = file
        st.button.side_effect = lambda *args, **kwargs: kwargs.get("key") == "chat-save-kyc"
        render_kyc_upload(st, self.api, {}, application=application)
        self.assertIn("PDF attachments (/EmbeddedFiles)", st.error.call_args.args[0])
        self.assertEqual(self.rows("SELECT * FROM account_application_documents"), [])

    def test_changing_category_or_application_changes_file_picker_key(self):
        application = self.api.get_account_application(self.ref)
        keys = []
        for category in apps.DOCUMENT_TYPES:
            st = MagicMock()
            st.selectbox.return_value = category
            st.file_uploader.return_value = None
            st.button.return_value = False
            render_kyc_upload(st, self.api, {}, application=application)
            key = st.file_uploader.call_args.kwargs["key"]
            self.assertIn(self.ref, key)
            self.assertIn(category, key)
            keys.append(key)
        self.assertEqual(len(set(keys)), 3)
        other = {**application, "application_ref": "VSA-0000000000000000"}
        render_kyc_upload(st, self.api, {}, application=other)
        self.assertNotEqual(st.file_uploader.call_args.kwargs["key"], keys[-1])

    def test_client_rejects_unknown_category_without_network_call(self):
        with patch.object(self.api, "_json") as request:
            with self.assertRaises(ValueError):
                self.api.upload_account_application_document(self.ref, "../wrong", b"fixture", "application/pdf")
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
