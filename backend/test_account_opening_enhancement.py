"""Synthetic content validation, owner reuse and conversational preparation tests."""

import io
import unittest
from unittest.mock import Mock, patch

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, TextStringObject

from backend.kyc_test_fixtures import document_bytes
from backend.test_account_opening import make_turn_request
from backend.test_account_provisioning import ProvisioningFixture, CONFIRMATION
from services import account_application_service as apps
from services.account_application_assistant import run_account_application_turn, redact_application_history
from services.agent_tools import execute_tool
from services.assistant_service import AssistantOrchestrator
from services.kyc_document_validation import KYCContentError, synthetic_pdf, validate_document
from services.llm_adapters import MockLLMProvider


class AccountOpeningEnhancementTests(ProvisioningFixture, unittest.TestCase):
    def ready_draft(self, account_type="CURRENT"):
        ref, _ = self.submitted(account_type=account_type, submit=False)
        apps.return_to_draft(self.arjun, ref)
        return ref

    def agent(self):
        return AssistantOrchestrator(llm_provider=MockLLMProvider([]), transcriber=Mock(), synthesizer=Mock())

    def turn(self, agent, text, conversation=None):
        return agent.process_turn(self.arjun, make_turn_request(text, conversation_id=conversation, response_language="en-IN"))

    def test_screenshot_all_three_documents_present_only_nominee_relationship_missing(self):
        ref = self.ready_draft()
        view = apps.update_application(self.arjun, ref, {"nominee_name": "Synthetic Nominee"})
        self.assertEqual(view["validation"]["missing_documents"], [])
        self.assertEqual([item["code"] for item in view["validation"]["errors"]], ["NOMINEE_INCOMPLETE"])
        self.assertEqual(view["validation"]["errors"][0]["field"], "nominee_relationship")
        self.assertTrue(all(doc["uploaded"] and doc["eligible_for_demo"] for doc in view["documents"]))
        self.assertFalse(apps.prepare_submission(self.arjun, ref)["ready"])

    def test_each_category_and_format_persists_and_survives_fresh_reads(self):
        ref = self.ready_draft()
        with patch("services.document_processing_service.extract_image_text_and_thumbnail", side_effect=AssertionError("Remote OCR must not run")):
            for category in apps.DOCUMENT_TYPES:
                for media in ("application/pdf", "image/png", "image/jpeg"):
                    content = document_bytes(self.arjun, ref, category, media)
                    apps.store_document(self.arjun, ref, category, content, media)
                    document = next(doc for doc in apps.get_document_status(self.arjun, ref)["documents"] if doc["document_type"] == category)
                    self.assertEqual(document["validation_status"], "FORMAT_VALIDATED")
                    self.assertEqual(document["verification_status"], "NOT_VERIFIED")
                    self.assertEqual(apps.open_document(self.arjun, ref, category)[0], content)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 3)

    def test_wrong_category_and_arbitrary_pdf_do_not_replace_persisted_document(self):
        ref = self.ready_draft()
        original = apps.open_document(self.arjun, ref, "AADHAAR_DEMO")[0]
        with self.assertRaises(apps.DocumentRejected):
            apps.store_document(self.arjun, ref, "AADHAAR_DEMO", document_bytes(self.arjun, ref, "PAN_DEMO"), "application/pdf")
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        output = io.BytesIO()
        writer.write(output)
        with self.assertRaises(apps.DocumentRejected):
            apps.store_document(self.arjun, ref, "AADHAAR_DEMO", output.getvalue(), "application/pdf")
        self.assertEqual(apps.open_document(self.arjun, ref, "AADHAAR_DEMO")[0], original)

    def test_invalid_pan_and_holder_address_mismatches_are_rejected(self):
        ref = self.ready_draft()
        cases = [("PAN_DEMO", {"pan_identifier": "123INVALID"}),
                 ("PAN_DEMO", {"holder_name": "Another Customer"}),
                 ("ADDRESS_PROOF_DEMO", {"city": "Chennai"}),
                 ("ADDRESS_PROOF_DEMO", {"proof_type": "UNSUPPORTED"}),
                 ("AADHAAR_DEMO", {"date_of_birth": "1990-01-01"})]
        for category, override in cases:
            with self.subTest(category=category, override=override):
                with self.assertRaises(apps.DocumentRejected):
                    apps.store_document(self.arjun, ref, category, document_bytes(self.arjun, ref, category, overrides=override), "application/pdf")
        self.assertEqual(apps.get_application(self.arjun, ref)["validation"]["missing_documents"], [])

    def test_valid_pan_format_is_masked_without_claiming_verification(self):
        ref = self.ready_draft()
        content = document_bytes(self.arjun, ref, "PAN_DEMO", overrides={"pan_identifier": "ABCDE1234F"})
        view = apps.store_document(self.arjun, ref, "PAN_DEMO", content, "application/pdf")
        self.assertNotIn("ABCDE1234F", str(view))
        doc = next(doc for doc in view["documents"] if doc["document_type"] == "PAN_DEMO")
        self.assertEqual(doc["masked_identifier"], "••••234F")
        self.assertEqual(doc["verification_status"], "NOT_VERIFIED")

    def test_name_matching_preserves_indic_vowel_marks(self):
        fields = {"full_name": "किरण"}
        matching = synthetic_pdf("PAN_DEMO", fields)
        self.assertTrue(validate_document(matching, "application/pdf", "PAN_DEMO", fields)["eligible_for_demo"])
        other_name = synthetic_pdf("PAN_DEMO", {"full_name": "करण"})
        with self.assertRaises(KYCContentError):
            validate_document(other_name, "application/pdf", "PAN_DEMO", fields)

    def test_corrupt_active_pdf_and_invalid_image_are_rejected(self):
        ref = self.ready_draft()
        for content, media in ((b"%PDF-1.7\nbroken", "application/pdf"),
                               (b"\x89PNG\r\n\x1a\ncorrupt", "image/png")):
            with self.assertRaises(apps.DocumentRejected):
                apps.store_document(self.arjun, ref, "AADHAAR_DEMO", content, media)
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer._root_object[NameObject("/OpenAction")] = DictionaryObject({
            NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert('not allowed')"),
        })
        output = io.BytesIO()
        writer.write(output)
        with self.assertRaisesRegex(apps.DocumentRejected, "Active PDF"):
            apps.store_document(self.arjun, ref, "AADHAAR_DEMO", output.getvalue(), "application/pdf")

    def test_real_document_format_recognition_remains_pending_authorized_verification(self):
        ref = self.ready_draft()
        reader = PdfReader(io.BytesIO(document_bytes(self.arjun, ref, "PAN_DEMO")))
        writer = PdfWriter()
        page = writer.add_page(reader.pages[0])
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 8 Tf 35 750 Td (PAN card ABCDE1234F - diagnostic recognition test, not an identity document) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        output = io.BytesIO()
        writer.write(output)
        view = apps.store_document(self.arjun, ref, "PAN_DEMO", output.getvalue(), "application/pdf")
        doc = next(doc for doc in view["documents"] if doc["document_type"] == "PAN_DEMO")
        self.assertTrue(doc["uploaded"])
        self.assertEqual(doc["verification_status"], "PENDING_VERIFICATION")
        self.assertFalse(doc["eligible_for_demo"])
        self.assertIn("PAN_DEMO", view["validation"]["missing_documents"])
        self.assertFalse(apps.prepare_submission(self.arjun, ref)["ready"])

    def test_removed_or_tampered_document_does_not_count_for_review(self):
        ref = self.ready_draft()
        apps.delete_document(self.arjun, ref, "PAN_DEMO")
        self.assertEqual(apps.get_document_status(self.arjun, ref)["missing_documents"], ["PAN_DEMO"])
        row = self.rows("SELECT * FROM account_application_documents WHERE document_type = 'AADHAAR_DEMO'")[0]
        path = apps._document_path(row["storage_id"], row["media_type"])
        content = path.read_bytes()
        path.write_bytes(content.replace(b"SYNTHETIC", b"synthetic", 1))
        self.assertEqual(path.stat().st_size, row["size_bytes"])
        self.assertIn("AADHAAR_DEMO", apps.get_document_status(self.arjun, ref)["missing_documents"])

    def test_document_read_failure_returns_consistent_checklist_instead_of_exception(self):
        from pathlib import Path
        ref = self.ready_draft()
        with patch.object(Path, "read_bytes", side_effect=OSError("synthetic read failure")):
            view = apps.get_application(self.arjun, ref)
        self.assertTrue(all(not doc["uploaded"] and not doc["eligible_for_demo"] for doc in view["documents"]))
        self.assertEqual(set(view["validation"]["missing_documents"]), set(apps.DOCUMENT_TYPES))

    def test_document_owner_and_application_association_enforced(self):
        ref = self.ready_draft()
        for operation in (lambda: apps.open_document(self.priya, ref, "PAN_DEMO"),
                          lambda: apps.delete_document(self.priya, ref, "PAN_DEMO"),
                          lambda: apps.reuse_customer_documents(self.priya, ref)):
            with self.assertRaises(apps.ApplicationNotFound):
                operation()
        self.execute_sql("UPDATE account_application_documents SET customer_key = 'demo-priya' WHERE document_type = 'PAN_DEMO';")
        self.assertIn("PAN_DEMO", apps.get_document_status(self.arjun, ref)["missing_documents"])
        with self.assertRaises(apps.ApplicationNotFound):
            apps.open_document(self.arjun, ref, "PAN_DEMO")

    def test_failed_upload_rolls_back_metadata_and_removes_new_file(self):
        ref = self.ready_draft()
        before = set(apps.DOCUMENT_ROOT.iterdir())
        self.execute_sql("CREATE TRIGGER fail_document BEFORE INSERT ON account_application_documents BEGIN SELECT RAISE(ABORT, 'synthetic persistence failure'); END;")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            apps.store_document(self.arjun, ref, "PAN_DEMO", document_bytes(self.arjun, ref, "PAN_DEMO", overrides={"holder_name": "ARJUN"}), "application/pdf")
        self.assertEqual(set(apps.DOCUMENT_ROOT.iterdir()), before)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 3)

    def test_reuse_existing_owner_details_documents_without_duplicate_drafts_or_accounts(self):
        original, _ = self.submitted()
        draft = apps.start_application(self.arjun, "SAVINGS")
        self.assertTrue(draft["validation"]["is_valid"])
        self.assertEqual(draft["fields"]["address_line"], "42 Synthetic Road")
        self.assertEqual(len(draft["reused_documents"]), 2)
        self.assertNotEqual(draft["application_ref"], original)
        repeated = apps.start_application(self.arjun, "SAVINGS")
        self.assertEqual(repeated["application_ref"], draft["application_ref"])
        self.assertEqual(len(self.rows("SELECT * FROM account_applications")), 2)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        apps.delete_document(self.arjun, draft["application_ref"], "PAN_DEMO")
        self.assertTrue(apps.open_document(self.arjun, original, "PAN_DEMO")[0])

    def test_current_account_reuses_two_documents_requests_only_missing_address_proof(self):
        self.submitted()
        draft = apps.start_application(self.arjun, "CURRENT")
        ref = draft["application_ref"]
        apps.update_application(self.arjun, ref, {"employment_category": "BUSINESS_OWNER"})
        self.assertEqual(apps.get_document_status(self.arjun, ref)["missing_documents"], ["ADDRESS_PROOF_DEMO"])
        answer, _ = run_account_application_turn(self.arjun, "What is missing?", "en-IN", execute_tool)
        self.assertIn("address proof", answer.lower())
        self.assertNotIn("Aadhaar demonstration document", answer)
        apps.store_document(self.arjun, ref, "ADDRESS_PROOF_DEMO", document_bytes(self.arjun, ref, "ADDRESS_PROOF_DEMO"), "application/pdf")
        self.assertTrue(apps.get_application(self.arjun, ref)["validation"]["is_valid"])

    def test_foreign_customer_documents_are_never_reused(self):
        self.submitted()
        draft = apps.start_application(self.priya, "SAVINGS")
        self.assertEqual(draft["reused_documents"], [])
        self.assertEqual(set(draft["validation"]["missing_documents"]), {"AADHAAR_DEMO", "PAN_DEMO"})

    def test_reuse_persistence_failure_is_reported_and_copies_roll_back(self):
        import sqlite3
        self.submitted()
        files = set(apps.DOCUMENT_ROOT.iterdir())
        self.execute_sql("CREATE TRIGGER fail_reuse BEFORE INSERT ON account_application_events WHEN NEW.event_type = 'DOCUMENT_REUSED' BEGIN SELECT RAISE(ABORT, 'synthetic reuse failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            apps.start_application(self.arjun, "SAVINGS")
        self.assertEqual(set(apps.DOCUMENT_ROOT.iterdir()), files)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 2)
        draft = apps.get_current_application(self.arjun)
        self.assertEqual(draft["validation"]["missing_documents"], ["AADHAAR_DEMO", "PAN_DEMO"])
        self.execute_sql("DROP TRIGGER fail_reuse;")
        recovered = apps.reuse_customer_documents(self.arjun, draft["application_ref"])
        self.assertTrue(recovered["validation"]["is_valid"])
        self.assertEqual(len(self.rows("SELECT * FROM account_applications")), 2)

    def test_conflicting_historical_detail_is_not_silently_overwritten(self):
        self.submitted()
        second, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, second, {"city": "Chennai"})
        review = apps.prepare_submission(self.arjun, second)
        apps.submit_application(self.arjun, second, review_digest=review["review_digest"], **CONFIRMATION)
        third = apps.start_application(self.arjun, "SAVINGS")
        self.assertIsNone(third["fields"]["city"])
        self.assertIn("city", third["detail_conflicts"])
        answer, _ = run_account_application_turn(self.arjun, "What next?", "en-IN", execute_tool)
        self.assertIn("conflicting", answer)

    def check_account_type(self, selection, expected):
        agent = self.agent()
        started = self.turn(agent, "Vaani, create an account for me.")
        self.assertIn("account", started.assistant_text.lower())
        current = apps.get_current_application(self.arjun)
        self.assertIsNone(current["account_type"])
        selected = self.turn(agent, selection, started.conversation_id)
        self.assertEqual(apps.get_current_application(self.arjun)["account_type"], expected)
        self.assertEqual(selected.tool_results[0].tool_name, "update_account_application")
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_conversation_savings_selection(self):
        self.check_account_type("A savings account please", "SAVINGS")

    def test_conversation_current_selection(self):
        self.check_account_type("Current account", "CURRENT")

    def test_conversation_salary_selection(self):
        self.check_account_type("I would like a salary account", "SALARY")

    def test_optional_nominee_pair_is_prompted_and_can_be_completed_or_cleared(self):
        ref = self.ready_draft("SAVINGS")
        apps.update_application(self.arjun, ref, {"nominee_name": "Synthetic Nominee"})
        agent = self.agent()
        prompted = self.turn(agent, "What next?")
        self.assertIn("nominee relationship", prompted.assistant_text.lower())
        completed = self.turn(agent, "spouse", prompted.conversation_id)
        self.assertTrue(completed.tool_results)
        self.assertTrue(apps.get_application(self.arjun, ref)["validation"]["is_valid"])
        self.turn(agent, "no nominee", prompted.conversation_id)
        view = apps.get_application(self.arjun, ref)
        self.assertIsNone(view["fields"]["nominee_name"])
        self.assertTrue(view["validation"]["is_valid"])

    def test_prepared_draft_review_navigation_never_submits_approves_or_provisions(self):
        ref = self.ready_draft("SAVINGS")
        agent = self.agent()
        result = self.turn(agent, "Review my application")
        self.assertEqual(result.tool_results[-1].data["ui_navigation"]["subfeature"], "Review & Submit")
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "DRAFT")
        self.turn(agent, "I confirm, submit my application", result.conversation_id)
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "DRAFT")
        self.assertEqual(self.rows("SELECT * FROM account_application_approvals"), [])
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_interrupted_workflow_and_voice_resume_use_same_draft(self):
        from uuid import uuid4
        from services.speech_interfaces import Transcription
        agent = self.agent()
        first = self.turn(agent, "Create an account")
        ref = apps.get_current_application(self.arjun)["application_ref"]
        self.turn(agent, "Create an account again", first.conversation_id)
        agent.transcriber.transcribe.return_value = Transcription(text="yes", languages=("en-IN",))
        resumed = agent.process_turn(self.arjun, make_turn_request(conversation_id=first.conversation_id, input_mode="speech", audio_upload_id=uuid4(), response_language="en-IN"))
        self.assertIn("Resuming", resumed.assistant_text)
        self.assertEqual(apps.get_current_application(self.arjun)["application_ref"], ref)
        self.assertEqual(len(self.rows("SELECT * FROM account_applications")), 1)

    def test_pasted_identity_identifiers_do_not_enter_model_history(self):
        execute = Mock(side_effect=AssertionError("No tool or provider should receive the identifier"))
        answer, _ = run_account_application_turn(self.arjun, "My PAN is ABCDE1234F", "en-IN", execute)
        self.assertNotIn("ABCDE1234F", answer)
        execute.assert_not_called()
        history = redact_application_history([{"role": "user", "user_text_or_transcript": "My PAN is ABCDE1234F"}])
        self.assertNotIn("ABCDE1234F", str(history))

    def test_reuse_endpoint_requires_authentication_and_owner(self):
        ref = self.ready_draft()
        path = f"/api/v1/me/account-applications/{ref}/reuse-documents"
        self.assertEqual(self.client.post(path).status_code, 401)
        self.login("priya")
        self.assertEqual(self.client.post(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
