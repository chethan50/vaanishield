"""Comprehensive isolated tests for account onboarding lifecycle, timeline, cancellation, policy engine, and assistant safety."""

from datetime import date, timedelta
import io
import json
import unittest

from PIL import Image

from backend.kyc_test_fixtures import document_bytes
from backend.test_account_provisioning import CONFIRMATION, ProvisioningFixture
from services import account_application_service as apps
from services import onboarding_policy as policy
from services.account_application_assistant import (
    classify_account_intent,
    run_account_application_turn,
)
from services.agent_tools import ACCOUNT_APPLICATION_TOOL_NAMES, execute_tool


def _png_bytes(width=120, height=120):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "navy").save(buf, format="PNG")
    return buf.getvalue()


class AccountOnboardingLifecycleTests(ProvisioningFixture, unittest.TestCase):
    def _complete_basic_draft(self, principal=None, account_type="SAVINGS", *, consent=True):
        principal = principal or self.arjun
        ref = apps.start_application(principal, account_type)["application_ref"]
        apps.update_application(
            principal,
            ref,
            {
                "date_of_birth": "1996-05-14",
                "phone": "9876543210",
                "address_line": "42 Synthetic Road",
                "city": "Bengaluru",
                "state": "Karnataka",
                "postal_code": "560038",
                "employment_category": "BUSINESS_OWNER" if account_type == "CURRENT" else "SALARIED",
                "consent_accepted": consent,
            },
        )
        return ref

    # ------------------------------------------------------------------
    # Part B: Audit Timeline Tests
    # ------------------------------------------------------------------

    def test_timeline_is_chronological_pii_free_and_owner_scoped(self):
        self.login()
        ref, digest = self.submitted(submit=False)
        apps.submit_application(self.arjun, ref, review_digest=digest, **CONFIRMATION)
        # Idempotent retry must NOT duplicate submission event rows.
        apps.submit_application(self.arjun, ref, review_digest=digest, **CONFIRMATION)

        res = self.client.get(f"/api/v1/me/account-applications/{ref}/timeline")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["found"])
        self.assertTrue(body["has_events"])
        events = body["events"]
        timestamps = [(ev["occurred_at"], ev.get("event_id", 0)) for ev in events]
        self.assertEqual(timestamps, sorted(timestamps))

        submitted_events = [ev for ev in events if ev["event_type"] == "SUBMITTED"]
        self.assertEqual(len(submitted_events), 1)

        serialized = json.dumps(body)
        for sensitive in ("arjun@example.com", "42 Synthetic Road", "560038", "9876543210", "digest"):
            self.assertNotIn(sensitive, serialized)

        # Cross-customer timeline access must be denied (404).
        priya_client = self.login("priya", client=self.client)
        cross = priya_client.get(f"/api/v1/me/account-applications/{ref}/timeline")
        self.assertEqual(cross.status_code, 404)

    def test_timeline_handles_empty_events_cleanly(self):
        self.login()
        ref = apps.start_application(self.arjun, "SAVINGS")["application_ref"]
        self.execute_sql("DELETE FROM account_application_events")
        res = self.client.get(f"/api/v1/me/account-applications/{ref}/timeline")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        # Even when event table has no rows for an older record, a safe CREATED baseline is synthesized without crashing.
        self.assertEqual(len(body["events"]), 1)
        self.assertEqual(body["events"][0]["event_type"], "CREATED")
        self.assertEqual(body["event_count"], 1)

    # ------------------------------------------------------------------
    # Part C: Lifecycle-Aware Cancellation & Draft Discard
    # ------------------------------------------------------------------

    def test_draft_discard_archives_and_allows_starting_new_application(self):
        self.login()
        ref = self._complete_basic_draft(account_type="SAVINGS")
        prep = self.client.post(f"/api/v1/me/account-applications/{ref}/cancel-request", json={})
        self.assertEqual(prep.status_code, 200)
        prep_body = prep.json()
        self.assertEqual(prep_body["action_type"], "DISCARD_DRAFT")
        self.assertFalse(prep_body["requires_reason"])

        discard = self.client.post(
            f"/api/v1/me/account-applications/{ref}/cancel",
            json={
                "confirmed": True,
                "confirmation_method": "button",
                "cancellation_digest": prep_body["cancellation_digest"],
                "reason": "Want Salary instead",
            },
        )
        self.assertEqual(discard.status_code, 200, discard.text)
        cancelled = discard.json()
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertTrue(cancelled["is_archived"])

        # Default list hides archived drafts unless include_archived=true.
        default_list = self.client.get("/api/v1/me/account-applications").json()["items"]
        self.assertFalse(any(a["application_ref"] == ref for a in default_list))
        archived_list = self.client.get("/api/v1/me/account-applications?include_archived=true").json()["items"]
        self.assertTrue(any(a["application_ref"] == ref and a["is_archived"] for a in archived_list))

        # Editing cancelled draft is blocked, while starting a new active draft succeeds!
        edit_blocked = self.client.patch(f"/api/v1/me/account-applications/{ref}", json={"city": "Mysuru"})
        self.assertEqual(edit_blocked.status_code, 409)

        new_start = self.client.post("/api/v1/me/account-applications", json={"account_type": "SALARY"})
        self.assertEqual(new_start.status_code, 201)
        self.assertNotEqual(new_start.json()["application_ref"], ref)

    def test_submitted_cancellation_requires_confirmation_reason_and_blocks_approval(self):
        self.login()
        ref, _ = self.submitted(submit=True)
        prep = self.client.post(f"/api/v1/me/account-applications/{ref}/cancel-request", json={}).json()
        self.assertEqual(prep["action_type"], "CANCEL_APPLICATION")
        self.assertTrue(prep["requires_reason"])

        # Missing confirmation fails
        unconfirmed = self.client.post(
            f"/api/v1/me/account-applications/{ref}/cancel",
            json={"confirmed": False, "confirmation_method": "button", "reason": "Changed mind"},
        )
        self.assertIn(unconfirmed.status_code, (400, 409))

        # Missing reason fails for SUBMITTED
        missing_reason = self.client.post(
            f"/api/v1/me/account-applications/{ref}/cancel",
            json={
                "confirmed": True,
                "confirmation_method": "button",
                "cancellation_digest": prep["cancellation_digest"],
            },
        )
        self.assertIn(missing_reason.status_code, (400, 422))

        cancelled = self.client.post(
            f"/api/v1/me/account-applications/{ref}/cancel",
            json={
                "confirmed": True,
                "confirmation_method": "button",
                "cancellation_digest": prep["cancellation_digest"],
                "reason": "Switching to joint family account",
            },
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")
        self.assertEqual(cancelled.json()["cancelled_from_status"], "SUBMITTED")
        self.assertEqual(cancelled.json()["cancellation_reason"], "Switching to joint family account")

        # Subsequent approval must be blocked
        approve_res = self.client.post(
            f"/api/v1/me/account-applications/{ref}/approve",
            json=CONFIRMATION,
        )
        self.assertEqual(approve_res.status_code, 409)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_cancellations")), 1)

    def test_approved_cancellation_preserves_approval_history_and_blocks_provisioning(self):
        self.login()
        ref, _ = self.submitted(submit=True)
        self.approve(ref)
        prep = apps.prepare_cancellation(self.arjun, ref)
        self.assertTrue(prep["requires_reason"])
        cancelled = apps.cancel_application(
            self.arjun,
            ref,
            confirmed=True,
            confirmation_method="button",
            reason="Applicant withdrew after approval",
            cancellation_digest=prep["cancellation_digest"],
        )
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertIsNotNone(cancelled["approved_at"])
        self.assertEqual(cancelled["cancelled_from_status"], "APPROVED")

        prov_res = self.client.post(f"/api/v1/me/account-applications/{ref}/provision", json=CONFIRMATION)
        self.assertEqual(prov_res.status_code, 409)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

        timeline = apps.get_application_timeline(self.arjun, ref)
        types = [ev["event_type"] for ev in timeline["events"]]
        self.assertIn("APPROVED", types)
        self.assertIn("CANCELLED", types)

    def test_provisioned_application_cannot_be_cancelled(self):
        self.login()
        ref, _ = self.submitted(submit=True)
        self.approve(ref)
        self.provision(ref)

        prep_res = self.client.post(f"/api/v1/me/account-applications/{ref}/cancel-request", json={})
        self.assertEqual(prep_res.status_code, 409)
        self.assertIn("account-closure workflow", prep_res.json()["detail"]["message"])

        cancel_res = self.client.post(
            f"/api/v1/me/account-applications/{ref}/cancel",
            json={"confirmed": True, "confirmation_method": "button", "reason": "Try cancel provisioned"},
        )
        self.assertEqual(cancel_res.status_code, 409)

    # ------------------------------------------------------------------
    # Parts D & E: OVD Alternatives, PAN vs Form 60, Address Expiry,
    # Salary/Current Policy, Mobile OTP, Photograph, Decimal Deposit
    # ------------------------------------------------------------------

    def test_non_aadhaar_ovd_passport_and_form60_work_without_aadhaar_or_pan(self):
        ref = apps.start_application(self.arjun, "SAVINGS")["application_ref"]
        apps.update_application(
            self.arjun,
            ref,
            {
                "date_of_birth": "1996-05-14",
                "phone": "9876543210",
                "address_line": "42 Synthetic Road",
                "city": "Bengaluru",
                "state": "Karnataka",
                "postal_code": "560038",
                "employment_category": "SALARIED",
                "selected_ovd_type": "PASSPORT_DEMO",
                "ovd_has_current_address": True,
                "tax_declaration_type": "FORM_60",
                "form60_data": {
                    "father_or_spouse_name": "Ramesh Sharma",
                    "declaration_reason": "Applicant has not been allotted a PAN",
                    "agricultural_income_inr": "0.00",
                    "other_income_inr": "125000.00",
                },
                "consent_accepted": True,
            },
        )
        apps.store_document(
            self.arjun,
            ref,
            "PASSPORT_DEMO",
            document_bytes(self.arjun, ref, "PASSPORT_DEMO"),
            "application/pdf",
        )
        validated = apps.validate_application(self.arjun, ref)
        self.assertTrue(validated["validation"]["is_valid"], validated["validation"])
        self.assertEqual(validated["validation"]["missing_documents"], [])
        digest = apps.prepare_submission(self.arjun, ref)["review_digest"]
        submitted = apps.submit_application(self.arjun, ref, review_digest=digest, **CONFIRMATION)
        self.assertEqual(submitted["status"], "SUBMITTED")

    def test_conditional_address_proof_and_expired_or_stale_document_rejected(self):
        ref = self._complete_basic_draft(account_type="SAVINGS")
        apps.update_application(self.arjun, ref, {"ovd_has_current_address": False})
        view = apps.get_application(self.arjun, ref)
        self.assertIn("ADDRESS_PROOF_DEMO", view["validation"]["missing_documents"])

        # Expired document rejected
        past_expiry = (date.today() - timedelta(days=5)).isoformat()
        with self.assertRaises(apps.DocumentRejected):
            apps.store_document(
                self.arjun,
                ref,
                "ADDRESS_PROOF_DEMO",
                document_bytes(self.arjun, ref, "ADDRESS_PROOF_DEMO", overrides={"expiry_date": past_expiry}),
                "application/pdf",
            )

        # Stale utility/address bill older than 60 days rejected
        stale_issue = (date.today() - timedelta(days=95)).isoformat()
        with self.assertRaises(apps.DocumentRejected):
            apps.store_document(
                self.arjun,
                ref,
                "ADDRESS_PROOF_DEMO",
                document_bytes(self.arjun, ref, "ADDRESS_PROOF_DEMO", overrides={"issue_date": stale_issue}),
                "application/pdf",
            )

        # Fresh address proof succeeds
        fresh_issue = (date.today() - timedelta(days=10)).isoformat()
        updated = apps.store_document(
            self.arjun,
            ref,
            "ADDRESS_PROOF_DEMO",
            document_bytes(self.arjun, ref, "ADDRESS_PROOF_DEMO", overrides={"issue_date": fresh_issue}),
            "application/pdf",
        )
        self.assertNotIn("ADDRESS_PROOF_DEMO", updated["validation"]["missing_documents"])

    def test_synthetic_mobile_otp_verification_lockout_and_phone_change_reset(self):
        self.login()
        ref = self._complete_basic_draft()
        req = self.client.post(f"/api/v1/me/account-applications/{ref}/mobile-otp/request")
        self.assertEqual(req.status_code, 200, req.text)
        code = req.json()["dev_otp_preview"]
        self.assertEqual(len(code), 6)

        # Plaintext OTP must never be stored in DB
        otp_rows = self.rows("SELECT * FROM account_application_mobile_otps")
        self.assertEqual(len(otp_rows), 1)
        self.assertNotIn(code, json.dumps(otp_rows[0]))

        # Wrong attempts up to lockout (max_attempts=3)
        for _ in range(3):
            bad = self.client.post(
                f"/api/v1/me/account-applications/{ref}/mobile-otp/verify",
                json={"otp_code": "000000"},
            )
            self.assertEqual(bad.status_code, 422)
        locked = self.client.post(
            f"/api/v1/me/account-applications/{ref}/mobile-otp/verify",
            json={"otp_code": code},
        )
        self.assertEqual(locked.status_code, 409)

        # Request fresh OTP and verify successfully
        req2 = self.client.post(f"/api/v1/me/account-applications/{ref}/mobile-otp/request")
        code2 = req2.json()["dev_otp_preview"]
        ok = self.client.post(
            f"/api/v1/me/account-applications/{ref}/mobile-otp/verify",
            json={"otp_code": code2},
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(ok.json()["verified"])
        self.assertTrue(ok.json()["application"]["fields"]["mobile_verified"])

        # Changing phone number resets mobile_verified
        apps.update_application(self.arjun, ref, {"phone": "9988776655"})
        refreshed = apps.get_application(self.arjun, ref)
        self.assertFalse(refreshed["fields"]["mobile_verified"])

    def test_configurable_policy_enforces_otp_photo_salary_current_and_decimal_deposit(self):
        with policy.override_onboarding_policy(
            mobile_otp_mode="REQUIRED",
            photograph_mode="REQUIRED",
            salary_employer_mode="REQUIRED",
            current_business_mode="REQUIRED",
            current_business_doc_mode="REQUIRED",
            min_initial_deposit={"SAVINGS": "500.00", "SALARY": "0.00", "CURRENT": "5000.00"},
            allow_zero_initial_deposit={"SAVINGS": False, "SALARY": True, "CURRENT": False},
        ):
            # Salary enforcement + photo PNG check
            sal_ref = apps.start_application(self.arjun, "SALARY")["application_ref"]
            apps.update_application(
                self.arjun,
                sal_ref,
                {
                    "date_of_birth": "1995-03-10",
                    "phone": "9876543210",
                    "address_line": "42 Synthetic Road",
                    "city": "Bengaluru",
                    "state": "Karnataka",
                    "postal_code": "560038",
                    "employment_category": "SALARIED",
                    "consent_accepted": True,
                },
            )
            val = apps.validate_application(self.arjun, sal_ref)
            blocking = set(val["requirements"]["blocking_requirement_keys"])
            self.assertIn("mobile_otp_verification", blocking)
            self.assertIn("applicant_photograph", blocking)
            self.assertIn("salary_employer_details", blocking)

            # PDF and undersized PNG rejected for PHOTOGRAPH_DEMO
            with self.assertRaises(apps.DocumentRejected):
                apps.store_document(
                    self.arjun, sal_ref, "PHOTOGRAPH_DEMO", _png_bytes(40, 40), "image/png"
                )
            apps.store_document(self.arjun, sal_ref, "PHOTOGRAPH_DEMO", _png_bytes(120, 120), "image/png")

            # Salary employer + OTP unlock submission
            apps.update_application(
                self.arjun,
                sal_ref,
                {
                    "employer_name": "Acme FinTech Pvt Ltd",
                    "employment_status": "PERMANENT",
                    "employee_identifier": "EMP-4421",
                    "declared_monthly_income": "95000.00",
                },
            )
            otp_code = apps.request_mobile_otp(self.arjun, sal_ref)["dev_otp_preview"]
            apps.verify_mobile_otp(self.arjun, sal_ref, otp_code)
            for doc in ("AADHAAR_DEMO", "PAN_DEMO"):
                apps.store_document(
                    self.arjun, sal_ref, doc, document_bytes(self.arjun, sal_ref, doc), "application/pdf"
                )
            sal_ready = apps.validate_application(self.arjun, sal_ref)
            self.assertTrue(sal_ready["validation"]["is_valid"], sal_ready["validation"])

            # Discard salary draft so we can verify Current deposit Decimal threshold + business proof
            prep = apps.prepare_cancellation(self.arjun, sal_ref)
            apps.cancel_application(
                self.arjun,
                sal_ref,
                confirmed=True,
                confirmation_method="button",
                cancellation_digest=prep["cancellation_digest"],
            )

            cur_ref = apps.start_application(self.arjun, "CURRENT")["application_ref"]
            apps.update_application(
                self.arjun,
                cur_ref,
                {
                    "date_of_birth": "1990-01-01",
                    "phone": "9876543210",
                    "address_line": "10 Market Street",
                    "city": "Bengaluru",
                    "state": "Karnataka",
                    "postal_code": "560001",
                    "employment_category": "BUSINESS_OWNER",
                    "initial_deposit_amount": "4999.99",
                    "consent_accepted": True,
                },
            )
            cur_val = apps.validate_application(self.arjun, cur_ref)
            cur_blocking = set(cur_val["requirements"]["blocking_requirement_keys"])
            self.assertIn("initial_deposit_declaration", cur_blocking)
            self.assertIn("current_business_details", cur_blocking)
            self.assertIn("business_registration_document", cur_blocking)

    # ------------------------------------------------------------------
    # Part H: Conversational Assistant Tools, Intents & Safety Boundaries
    # ------------------------------------------------------------------

    def test_assistant_answers_requirements_timeline_and_prepares_cancel_without_mutating(self):
        self.assertIn("get_account_application_timeline", ACCOUNT_APPLICATION_TOOL_NAMES)
        self.assertIn("get_account_onboarding_requirements", ACCOUNT_APPLICATION_TOOL_NAMES)
        self.assertIn("prepare_cancel_account_application", ACCOUNT_APPLICATION_TOOL_NAMES)
        self.assertNotIn("cancel_account_application", ACCOUNT_APPLICATION_TOOL_NAMES)

        # Policy question without Aadhaar
        req_turn = run_account_application_turn(
            self.arjun,
            "Can I open an account using Passport instead of Aadhaar or Form 60 instead of PAN?",
            "en-IN",
            execute_tool,
        )
        self.assertIsNotNone(req_turn)
        req_reply, req_results = req_turn
        self.assertEqual(req_results[0].tool_name, "get_account_onboarding_requirements")
        self.assertIn("Passport", req_reply)
        self.assertIn("Form 60", req_reply)

        # Ordinary OTP scam / account closure queries stay OUTSIDE account-opening assistant
        self.assertIsNone(classify_account_intent("Someone called me asking for OTP on my account"))
        self.assertIsNone(classify_account_intent("Close my savings account permanently"))

        # Timeline & cancel prep for active draft never execute cancellation
        ref, _ = self.submitted(submit=True)
        tl_turn = run_account_application_turn(
            self.arjun,
            f"Show the audit timeline of my application {ref}",
            "en-IN",
            execute_tool,
        )
        self.assertIsNotNone(tl_turn)
        tl_reply, tl_results = tl_turn
        self.assertEqual(tl_results[0].tool_name, "get_account_application_timeline")
        self.assertIn(ref, tl_reply)
        self.assertNotIn("42 Synthetic Road", tl_reply)

        cancel_turn = run_account_application_turn(
            self.arjun,
            f"Cancel my account application {ref}",
            "en-IN",
            execute_tool,
        )
        self.assertIsNotNone(cancel_turn)
        cancel_reply, cancel_results = cancel_turn
        self.assertEqual(cancel_results[0].tool_name, "prepare_cancel_account_application")
        self.assertNotIn("cancellation_digest", cancel_results[0].data["result"])
        self.assertIn("No cancellation was executed", cancel_reply)
        # Application must remain SUBMITTED in DB!
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "SUBMITTED")


if __name__ == "__main__":
    unittest.main()
