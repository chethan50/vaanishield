"""Targeted Security Verification for Loan Management Phase 2B (Audits A-E & LLM Boundaries)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from backend.main import app
from services import (
    agent_tools,
    banking_service,
    database,
    loan_payment_service,
    loan_schedule_service,
    pending_action_service,
    seed_data,
)
from services.assistant_service import AssistantOrchestrator
from services.principal import CustomerPrincipal


def _principal(key: str, session_id=None) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key,
        session_id or uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


class _InjectedStageFailure(RuntimeError):
    """Deterministic failure injected at a specific SQL stage."""


class _FailureInjectingConnection:
    """Proxy around SQLite connection that fails when SQL matches a target substring."""

    def __init__(self, inner, fail_substring: str):
        self._inner = inner
        self._fail_substring = fail_substring
        self._triggered = False

    def execute(self, sql, parameters=(), /):
        if not self._triggered and self._fail_substring in sql:
            self._triggered = True
            raise _InjectedStageFailure(f"Injected failure at stage: {self._fail_substring}")
        return self._inner.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestLoanPhase2BSecurityVerification(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase2b_sec.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.current_principal = _principal("demo-arjun")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.current_principal
        self.client = TestClient(app)

        self.arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        self.arjun_account_ref = banking_service.get_account_balance("demo-arjun")[0]["account_ref"]
        self.priya_loan_ref = banking_service.get_loan_details("demo-priya")[0]["loan_ref"]
        self.priya_account_ref = banking_service.get_account_balance("demo-priya")[0]["account_ref"]

        self.arjun_schedule = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14)
        )
        self.inst1 = self.arjun_schedule["installments"][0]
        self.inst2 = self.arjun_schedule["installments"][1]

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def _snapshot_state(self, customer_key: str = "demo-arjun"):
        conn = database.get_connection()
        try:
            bal = Decimal(str(banking_service.get_account_balance(customer_key)[0]["balance"])).quantize(Decimal("0.01"))
            loan = banking_service.get_loan_details(customer_key)[0]
            tx_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            pay_count = conn.execute("SELECT COUNT(*) FROM loan_repayment_payments").fetchone()[0]
            paid_rep_count = conn.execute("SELECT COUNT(*) FROM loan_repayments WHERE status = 'PAID'").fetchone()[0]
            return {
                "balance": bal,
                "outstanding": Decimal(str(loan["outstanding_amount"])).quantize(Decimal("0.01")),
                "next_emi_date": loan["next_emi_date"],
                "tx_count": tx_count,
                "pay_count": pay_count,
                "paid_rep_count": paid_rep_count,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # AUDIT A: Failure Audit Logging & 7-Stage Atomicity
    # ------------------------------------------------------------------
    def test_audit_a_seven_stage_failure_atomicity_and_preserved_failure_audit(self):
        stages = [
            ("account_balance_update", "UPDATE accounts"),
            ("transaction_insert", "INSERT INTO transactions"),
            ("transaction_public_ref_insert", "INSERT INTO transaction_public_refs"),
            ("repayment_status_update", "UPDATE loan_repayments"),
            ("payment_reconciliation_insert", "INSERT INTO loan_repayment_payments"),
            ("confirmation_consumption", "UPDATE pending_actions"),
            ("success_audit_insert", "LOAN_EMI_PAYMENT_EXECUTED"),
        ]
        real_get_conn = database.get_connection

        for stage_name, sql_marker in stages:
            with self.subTest(stage=stage_name):
                chal = loan_payment_service.create_emi_payment_challenge(
                    self.current_principal,
                    self.arjun_loan_ref,
                    schedule_ref=self.arjun_schedule["schedule_ref"],
                    repayment_ref=self.inst1["repayment_ref"],
                    account_ref=self.arjun_account_ref,
                    as_of_date=date(2026, 11, 14),
                )
                before = self._snapshot_state()
                conn_calls = {"n": 0}

                def injected_conn():
                    conn_calls["n"] += 1
                    c = real_get_conn()
                    # Fail only on the first connection (the atomic payment transaction),
                    # leaving the independent failure-audit connection untouched.
                    if conn_calls["n"] == 1:
                        return _FailureInjectingConnection(c, sql_marker)
                    return c

                with patch.object(database, "get_connection", side_effect=injected_conn):
                    with self.assertRaises(_InjectedStageFailure):
                        loan_payment_service.confirm_emi_payment(
                            self.current_principal,
                            chal["confirmation_id"],
                            loan_ref=self.arjun_loan_ref,
                            confirmed=True,
                            idempotency_key=f"fail-stage-{stage_name}",
                            as_of_date=date(2026, 11, 14),
                        )

                after = self._snapshot_state()
                self.assertEqual(after, before, f"Partial state persisted at stage {stage_name}")

                conn = database.get_connection()
                try:
                    pa = conn.execute(
                        "SELECT status FROM pending_actions WHERE confirmation_id = ?",
                        (chal["confirmation_id"],),
                    ).fetchone()
                    self.assertEqual(pa["status"], "pending")

                    fail_audits = conn.execute(
                        "SELECT details FROM audit_logs WHERE action = 'LOAN_EMI_PAYMENT_FAILED' ORDER BY log_id DESC LIMIT 1"
                    ).fetchone()
                    self.assertIsNotNone(fail_audits, f"Missing failure audit at stage {stage_name}")
                    details = json.loads(fail_audits["details"])
                    self.assertEqual(details["confirmation_id"], chal["confirmation_id"])
                    self.assertEqual(details["error_type"], "_InjectedStageFailure")
                    # Sensitive secrets / full account numbers must not appear in failure audit.
                    self.assertNotIn("idempotency_key", details)
                    self.assertNotIn("3456", fail_audits["details"])
                finally:
                    conn.close()

    # ------------------------------------------------------------------
    # AUDIT B: Idempotency Matrix (Cases 1-9)
    # ------------------------------------------------------------------
    def test_audit_b_idempotency_matrix_and_isolation(self):
        # Create second active account for Arjun to test different-account key reuse
        conn = database.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO accounts (customer_id, account_number, account_type, balance, status, opened_at)
                VALUES (1, '9999000088887777', 'SAVINGS', 150000.0, 'ACTIVE', '2026-01-01')
                """
            )
            conn.commit()
        finally:
            conn.close()
        arjun_accounts = banking_service.get_account_balance("demo-arjun")
        second_account_ref = next(a["account_ref"] for a in arjun_accounts if a["account_ref"] != self.arjun_account_ref)

        # Case 1 & 7: Same customer, same key, same installment, same account -> replay returns original result
        chal1 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst1["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        res1 = loan_payment_service.confirm_emi_payment(
            self.current_principal,
            chal1["confirmation_id"],
            loan_ref=self.arjun_loan_ref,
            confirmed=True,
            idempotency_key="idem-matrix-shared-01",
            as_of_date=date(2026, 11, 14),
        )
        self.assertFalse(res1["idempotent_replay"])
        retry1 = loan_payment_service.confirm_emi_payment(
            self.current_principal,
            chal1["confirmation_id"],
            loan_ref=self.arjun_loan_ref,
            confirmed=True,
            idempotency_key="idem-matrix-shared-01",
            as_of_date=date(2026, 11, 14),
        )
        self.assertTrue(retry1["idempotent_replay"])
        self.assertEqual(retry1["payment"]["payment_ref"], res1["payment"]["payment_ref"])
        self.assertEqual(retry1["payment"]["transaction_ref"], res1["payment"]["transaction_ref"])

        # Case 2: Same customer, same key, different installment -> conflict
        chal2 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst2["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal2["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-matrix-shared-01",
                as_of_date=date(2026, 11, 14),
            )

        # Case 3: Same customer, same key, different account -> conflict
        chal3 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst2["repayment_ref"],
            account_ref=second_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal3["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-matrix-shared-01",
                as_of_date=date(2026, 11, 14),
            )

        # Case 6: Same installment (#1 already paid), different key -> conflict
        with self.assertRaises(pending_action_service.PendingActionConflict):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal1["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-matrix-different-key",
                as_of_date=date(2026, 11, 14),
            )

        # Case 5: Different customer (Priya), same key -> isolated & succeeds independently
        priya_principal = _principal("demo-priya")
        priya_sched = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-priya", self.priya_loan_ref, as_of_date=date(2026, 11, 14)
        )
        priya_chal = loan_payment_service.create_emi_payment_challenge(
            priya_principal,
            self.priya_loan_ref,
            repayment_ref=priya_sched["installments"][0]["repayment_ref"],
            account_ref=self.priya_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        priya_res = loan_payment_service.confirm_emi_payment(
            priya_principal,
            priya_chal["confirmation_id"],
            loan_ref=self.priya_loan_ref,
            confirmed=True,
            idempotency_key="idem-matrix-shared-01",
            as_of_date=date(2026, 11, 14),
        )
        self.assertEqual(priya_res["status"], "executed")
        self.assertNotEqual(priya_res["payment"]["payment_ref"], res1["payment"]["payment_ref"])

    # ------------------------------------------------------------------
    # AUDIT C: Confirmation Replay & Binding (Cases 1-12)
    # ------------------------------------------------------------------
    def test_audit_c_confirmation_replay_and_binding(self):
        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst1["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )

        # 2. Confirm from different customer -> NotFound
        with self.assertRaises(pending_action_service.PendingActionNotFound):
            loan_payment_service.confirm_emi_payment(
                _principal("demo-priya"),
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0001",
            )

        # 3. Confirm from different session -> NotFound
        with self.assertRaises(pending_action_service.PendingActionNotFound):
            loan_payment_service.confirm_emi_payment(
                _principal("demo-arjun"),
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0002",
            )

        # 4. Confirm for different loan -> Conflict
        with self.assertRaises(pending_action_service.PendingActionConflict):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.priya_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0003",
            )

        # 12. Attempt to use EMI confirmation as block_card via pending_action_service -> Conflict
        arjun_card_ref = self.client.get("/api/v1/me/cards").json()[0]["card_ref"]
        with self.assertRaises(pending_action_service.PendingActionConflict):
            pending_action_service.confirm_pending_action(
                self.current_principal,
                chal["confirmation_id"],
                ConfirmationRequest(
                    conversation_id=uuid4(),
                    original_turn_id=uuid4(),
                    action_type="block_card",
                    card_ref=arjun_card_ref,
                    confirmed=True,
                ),
            )

        # 9. Change installment effective status (advance as_of_date past due_date -> OVERDUE) -> Conflict
        future_date = date.fromisoformat(self.inst1["due_date"]) + timedelta(days=5)
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0004",
                as_of_date=future_date,
            )

        # 8. Change account status after challenge -> Conflict
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET status = 'FROZEN' WHERE customer_id = 1")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0005",
                as_of_date=date(2026, 11, 14),
            )
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET status = 'ACTIVE' WHERE customer_id = 1")
            conn.commit()
        finally:
            conn.close()

        # 7. Change account balance after challenge -> Conflict
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET balance = balance + 10.0 WHERE customer_id = 1")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0006",
                as_of_date=date(2026, 11, 14),
            )

        # 5 & 6. Creating a new challenge in same session/context supersedes the old one
        chal_new = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst2["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        with self.assertRaises(pending_action_service.PendingActionConflict):
            loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-replay-0007",
                as_of_date=date(2026, 11, 14),
            )

        # 10. Expire confirmation -> expired status, no debit
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE pending_actions SET expires_at = '2020-01-01T00:00:00+00:00' WHERE confirmation_id = ?",
                (chal_new["confirmation_id"],),
            )
            conn.commit()
        finally:
            conn.close()
        exp_res = loan_payment_service.confirm_emi_payment(
            self.current_principal,
            chal_new["confirmation_id"],
            loan_ref=self.arjun_loan_ref,
            confirmed=True,
            idempotency_key="idem-replay-0008",
            as_of_date=date(2026, 11, 14),
        )
        self.assertEqual(exp_res["status"], "expired")

    # ------------------------------------------------------------------
    # AUDIT D: Transaction & Repayment Reconciliation (Loans Balance & Due Date)
    # ------------------------------------------------------------------
    def test_audit_d_full_reconciliation_including_loan_principal_and_next_due_date(self):
        loan_before = banking_service.get_loan_details("demo-arjun")[0]
        outstanding_before = Decimal(str(loan_before["outstanding_amount"])).quantize(Decimal("0.01"))
        rem_tenure_before = int(loan_before["remaining_tenure_months"])
        principal_comp = Decimal(self.inst1["principal_component"])
        interest_comp = Decimal(self.inst1["interest_component"])
        self.assertGreater(interest_comp, Decimal("0.00"))

        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst1["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        res = loan_payment_service.confirm_emi_payment(
            self.current_principal,
            chal["confirmation_id"],
            loan_ref=self.arjun_loan_ref,
            confirmed=True,
            idempotency_key="idem-recon-0001",
            as_of_date=date(2026, 11, 14),
        )
        self.assertEqual(res["status"], "executed")

        loan_after = banking_service.get_loan_details("demo-arjun")[0]
        outstanding_after = Decimal(str(loan_after["outstanding_amount"])).quantize(Decimal("0.01"))
        # Principal reduced by principal_component ONLY (not EMI which includes interest).
        self.assertEqual(outstanding_after, outstanding_before - principal_comp)
        self.assertNotEqual(outstanding_after, outstanding_before - Decimal(self.inst1["emi_amount"]))
        self.assertEqual(int(loan_after["remaining_tenure_months"]), rem_tenure_before - 1)
        self.assertEqual(loan_after["next_emi_date"], self.inst2["due_date"])

        # Schedule must NOT flip to stale after a recorded repayment.
        sched_after = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref)["schedule"]
        self.assertFalse(sched_after["is_stale"])

    # ------------------------------------------------------------------
    # AUDIT E: Deterministic Barrier Concurrency (Same Key, Same Installment, Contended Balance)
    # ------------------------------------------------------------------
    def test_audit_e_barrier_concurrency_same_key_and_contended_balance(self):
        # 1. Two concurrent requests with the same idempotency key (barrier-synchronized)
        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.inst1["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=date(2026, 11, 14),
        )
        barrier = threading.Barrier(2)

        def call_same_key():
            barrier.wait(timeout=5)
            return loan_payment_service.confirm_emi_payment(
                self.current_principal,
                chal["confirmation_id"],
                loan_ref=self.arjun_loan_ref,
                confirmed=True,
                idempotency_key="idem-barrier-same-01",
                as_of_date=date(2026, 11, 14),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(call_same_key)
            f2 = pool.submit(call_same_key)
            r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

        self.assertEqual(r1["payment"]["payment_ref"], r2["payment"]["payment_ref"])
        self.assertEqual(r1["payment"]["transaction_ref"], r2["payment"]["transaction_ref"])
        self.assertEqual(sorted([r1["idempotent_replay"], r2["idempotent_replay"]]), [False, True])

        # 2. Two different installments contending for a balance sufficient for only 1 EMI
        emi_val = Decimal(self.inst2["emi_amount"])
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET balance = ? WHERE customer_id = 1", (float(emi_val + Decimal("5.00")),))
            conn.commit()
        finally:
            conn.close()

        inst3 = self.arjun_schedule["installments"][2]
        p_a = _principal("demo-arjun")
        p_b = _principal("demo-arjun")
        c_a = loan_payment_service.create_emi_payment_challenge(
            p_a, self.arjun_loan_ref, repayment_ref=self.inst2["repayment_ref"],
            account_ref=self.arjun_account_ref, as_of_date=date(2026, 11, 14),
        )
        c_b = loan_payment_service.create_emi_payment_challenge(
            p_b, self.arjun_loan_ref, repayment_ref=inst3["repayment_ref"],
            account_ref=self.arjun_account_ref, as_of_date=date(2026, 11, 14),
        )
        barrier2 = threading.Barrier(2)

        def call_contended(prin, cid, key):
            barrier2.wait(timeout=5)
            try:
                return ("ok", loan_payment_service.confirm_emi_payment(
                    prin, cid, loan_ref=self.arjun_loan_ref, confirmed=True,
                    idempotency_key=key, as_of_date=date(2026, 11, 14),
                ))
            except Exception as exc:
                return ("err", type(exc).__name__)

        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(call_contended, p_a, c_a["confirmation_id"], "idem-contend-a-001")
            fb = pool.submit(call_contended, p_b, c_b["confirmation_id"], "idem-contend-b-001")
            ra, rb = fa.result(timeout=10), fb.result(timeout=10)

        statuses = sorted([ra[0], rb[0]])
        self.assertEqual(statuses, ["err", "ok"])
        final_bal = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        self.assertEqual(final_bal, Decimal("5.00"))

    # ------------------------------------------------------------------
    # LLM & MULTILINGUAL BOUNDARIES
    # ------------------------------------------------------------------
    def test_llm_boundaries_and_multilingual_confirmation_safety(self):
        bal_before = self._snapshot_state()["balance"]
        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orch = AssistantOrchestrator()

        # Plain "yes" without any pending challenge must never execute a payment
        yes_resp = orch.process_turn(
            self.current_principal,
            AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text="yes",
            ),
        )
        conv_id = yes_resp.conversation_id
        self.assertIsNone(yes_resp.pending_action)
        self.assertEqual(self._snapshot_state()["balance"], bal_before)

        # LLM tool schema rejects arbitrary amount overrides; service layer also rejects mismatched amount
        with self.assertRaises(ValueError):
            agent_tools.execute_tool(
                "propose_pay_loan_emi",
                self.current_principal,
                {"loan_ref": self.arjun_loan_ref, "amount": "1.00"},
                conversation_id=conv_id,
                original_turn_id=yes_resp.turn_id,
            )
        with self.assertRaises(loan_payment_service.LoanPaymentValidationError):
            loan_payment_service.create_emi_payment_challenge(
                self.current_principal,
                self.arjun_loan_ref,
                amount="1.00",
                as_of_date=date(2026, 11, 14),
            )
        self.assertEqual(self._snapshot_state()["balance"], bal_before)

        # Multilingual Hindi & Kannada EMI payment proposal routes cleanly without debiting
        for lang_text in ("मेरी अगली ईएमआई भरनी है", "ನನ್ನ ಇಎಂಐ ಪಾವತಿಸಿ"):
            resp = orch.process_turn(
                self.current_principal,
                AssistantTurnRequest(
                    conversation_id=conv_id,
                    client_turn_id=uuid4(),
                    input_mode="text",
                    output_mode="text",
                    text=lang_text,
                ),
            )
            self.assertIsNotNone(resp.pending_action)
            self.assertEqual(resp.pending_action.action.action_type, "pay_loan_emi")
            raw_json = resp.model_dump_json()
            for forbidden in ("account_id", "customer_id", "loan_id", "repayment_id"):
                self.assertNotIn(forbidden, raw_json)
            self.assertEqual(self._snapshot_state()["balance"], bal_before)


if __name__ == "__main__":
    unittest.main()
