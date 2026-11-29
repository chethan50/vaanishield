"""Cookie-authenticated card operations against disposable SQLite databases only."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from backend import main
from backend.test_account_provisioning import ProvisioningFixture
from services import database
from services.banking_service import get_card_details
from services.conversation_service import create_conversation, save_user_turn
from services.pending_action_service import create_card_pending_action, confirm_card_pending_action, PendingActionConflict


class CardFixture(ProvisioningFixture):
    def setUp(self):
        super().setUp()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO accounts(customer_id,account_number,account_type,balance,status) VALUES(2,'VS20000002','SAVINGS',100,'ACTIVE')")
            conn.executemany("INSERT INTO cards(account_id,card_type,last_four,status,expiry_date) VALUES(?,?,?,?,?)", [
                (1,"CREDIT","9001","ACTIVE","12/29"), (1,"DEBIT","9002","FROZEN","12/29"),
                (1,"DEBIT","9003","BLOCKED","12/29"), (2,"CREDIT","9001","ACTIVE","12/29"),
            ])
            conn.commit()
        self.cards = {c["status"]: c for c in get_card_details(1)}
        self.foreign = get_card_details(2)[0]
        self.login()

    def prepare(self, ref, operation, *, expected=200):
        path = "block-request" if operation == "block_card" else "freeze-request"
        response = self.client.post(f"/api/v1/me/cards/{ref}/{path}",
            json={} if operation == "block_card" else {"freeze": operation == "freeze_card"})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def confirm(self, ref, operation, token, *, confirmed=True, expected=200):
        path = "block" if operation == "block_card" else "freeze"
        body = {"confirmed": confirmed, "confirmation_id": token}
        if path == "freeze": body["freeze"] = operation == "freeze_card"
        response = self.client.post(f"/api/v1/me/cards/{ref}/{path}", json=body)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def card_status(self, ref):
        return next(c["status"] for c in get_card_details(1) if c["card_ref"] == ref)

    def security_audits(self):
        return self.rows("SELECT * FROM audit_logs WHERE action IN ('CARD_FROZEN','CARD_UNFROZEN','CARD_BLOCK_CONFIRMED')")


class CardOperationTests(CardFixture, unittest.TestCase):
    def test_card_retrieval_uses_owner_opaque_references_and_masks_data(self):
        response = self.client.get("/api/v1/me/cards")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 3)
        for card in response.json():
            self.assertRegex(card["card_ref"], r"^VSC-[A-F0-9]{24}$")
            self.assertNotIn("card_id", card)
            self.assertNotIn("customer_id", card)
            self.assertNotIn("card_number", card)
        self.assertNotIn(self.foreign["card_ref"], response.text)

    def test_freeze_unfreeze_and_repeated_intents_are_idempotent(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        for operation, target, changed in (("freeze_card","FROZEN",True), ("freeze_card","FROZEN",False),
                                           ("unfreeze_card","ACTIVE",True), ("unfreeze_card","ACTIVE",False)):
            before = self.card_status(ref)
            proposal = self.prepare(ref, operation)
            self.assertEqual(self.card_status(ref), before)
            result = self.confirm(ref, operation, proposal["confirmation_id"])
            self.assertEqual(result["status"], target)
            self.assertEqual(result["changed"], changed)
            self.confirm(ref, operation, proposal["confirmation_id"], expected=409)
        self.assertEqual(len(self.security_audits()), 2)
        self.assertEqual(len(self.rows("SELECT * FROM notifications WHERE event_ref LIKE 'card-operation-%'")), 2)
        self.assertEqual(get_card_details(2)[0]["status"], "ACTIVE")

    def test_block_active_and_frozen_cards_and_never_unblock(self):
        for previous in ("ACTIVE", "FROZEN"):
            ref = self.cards[previous]["card_ref"]
            proposal = self.prepare(ref, "block_card")
            self.assertIn("permanent", proposal["message"].lower())
            self.assertEqual(self.card_status(ref), previous)
            result = self.confirm(ref, "block_card", proposal["confirmation_id"])
            self.assertEqual(result["previous_status"], previous)
            self.assertEqual(result["status"], "BLOCKED")
            for operation in ("freeze_card", "unfreeze_card", "block_card"):
                self.prepare(ref, operation, expected=409)
            self.confirm(ref,"unfreeze_card",proposal["confirmation_id"],expected=409)
        self.assertEqual(len(self.security_audits()), 2)

    def test_foreign_unknown_and_nonopaque_cards_cannot_be_mutated(self):
        unknown = "VSC-" + "0" * 24
        for operation in ("freeze_card", "unfreeze_card", "block_card"):
            foreign = self.prepare(self.foreign["card_ref"], operation, expected=404)
            absent = self.prepare(unknown, operation, expected=404)
            self.assertEqual(foreign, absent)
            for ref in ("9001", "1", "invalid-ref"):
                self.prepare(ref, operation, expected=404)
            self.confirm(self.foreign["card_ref"], operation, str(uuid4()), expected=404)
        self.assertFalse(self.security_audits())

    def test_missing_body_or_token_cannot_bypass_confirmation(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        for kwargs in ({}, {"params":{"freeze":True}}, {"json":{"freeze":True,"confirmed":True}},
                       {"json":{"freeze":True,"confirmed":False}}):
            response = self.client.post(f"/api/v1/me/cards/{ref}/freeze", **kwargs)
            self.assertEqual(response.status_code, 422, response.text)
        proposal = self.prepare(ref,"freeze_card")
        self.confirm(ref,"freeze_card",proposal["confirmation_id"],confirmed=False)
        self.assertEqual(self.card_status(ref), "ACTIVE")
        self.assertFalse(self.security_audits())

    def test_confirmation_is_bound_to_card_and_operation(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"freeze_card")["confirmation_id"]
        self.confirm(self.cards["FROZEN"]["card_ref"],"freeze_card",token,expected=409)
        self.confirm(ref,"unfreeze_card",token,expected=409)
        self.confirm(ref,"block_card",token,expected=409)
        self.assertEqual(self.card_status(ref), "ACTIVE")
        self.assertFalse(self.security_audits())
        self.confirm(ref,"freeze_card",token)

    def test_expiry_is_recorded_without_state_change_or_success_audit(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"block_card")["confirmation_id"]
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE pending_actions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE confirmation_id = ?", (token,))
            conn.commit()
        self.confirm(ref,"block_card",token,expected=409)
        self.assertEqual(self.rows("SELECT status FROM pending_actions WHERE confirmation_id = ?",(token,))[0]["status"], "expired")
        self.assertEqual(self.card_status(ref), "ACTIVE")
        self.assertFalse(self.security_audits())

    def test_confirmation_is_bound_to_session_and_logout_revocation(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"block_card")["confirmation_id"]
        self.assertEqual(self.client.delete("/api/v1/auth/demo/session").status_code, 200)
        self.confirm(ref,"block_card",token,expected=401)
        self.login()
        self.confirm(ref,"block_card",token,expected=404)
        self.assertEqual(self.card_status(ref), "ACTIVE")

    def test_unauthenticated_routes_and_legacy_routes_have_no_bypass(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        with TestClient(main.app) as other:
            for path in ("freeze-request","block-request","freeze","block"):
                self.assertEqual(other.post(f"/api/v1/me/cards/{ref}/{path}",json={}).status_code,401)
            self.assertEqual(other.get("/api/v1/me/cards").status_code,401)
            self.assertEqual(other.post("/api/agent/request-card-block",headers={"X-VaaniShield-Token":"demo-token"}).status_code,401)
        for path in ("request-card-block","confirm-card-block"):
            self.assertEqual(self.client.post(f"/api/agent/{path}").status_code,410)
        from services import banking_service
        for name in ("request_card_block","confirm_card_block","request_customer_card_block","confirm_customer_card_block","toggle_card_freeze"):
            with self.assertRaises(banking_service.CardConflictError):
                getattr(banking_service,name)(1,1)

    def test_atomic_rollback_when_notification_cannot_be_created(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"block_card")["confirmation_id"]
        with patch("services.card_operations.create_card_security_notification", return_value=False):
            self.confirm(ref,"block_card",token,expected=409)
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertFalse(self.security_audits())
        self.assertEqual(self.rows("SELECT status FROM pending_actions WHERE confirmation_id = ?",(token,))[0]["status"],"pending")
        self.confirm(ref,"block_card",token)

    def test_audit_has_actual_transition_actor_timestamp_and_no_pii(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"freeze_card")["confirmation_id"]
        self.confirm(ref,"freeze_card",token)
        audit = self.security_audits()[0]
        details = json.loads(audit["details"])
        self.assertEqual(details["card_ref"],ref)
        self.assertEqual(details["operation"],"freeze_card")
        self.assertEqual(details["previous_state"],"ACTIVE")
        self.assertEqual(details["new_state"],"FROZEN")
        self.assertEqual(details["actor"],"demo-arjun")
        self.assertEqual(details["outcome"],"succeeded")
        self.assertTrue(details["timestamp"])
        self.assertEqual(audit["customer_id"],1)
        self.assertNotIn(self.password,audit["details"])
        self.assertNotIn("@",audit["details"])

    def test_concurrent_confirmation_executes_once(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        token = self.prepare(ref,"freeze_card")["confirmation_id"]
        cookies = dict(self.client.cookies)
        def confirm():
            with TestClient(main.app) as client:
                client.cookies.update(cookies)
                return client.post(f"/api/v1/me/cards/{ref}/freeze",json={"freeze":True,"confirmed":True,"confirmation_id":token}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _:confirm(),range(2)))
        self.assertEqual(sorted(statuses),[200,409])
        self.assertEqual(len(self.security_audits()),1)

    def test_state_version_rejects_old_chat_proposal_after_state_cycles(self):
        ref = self.cards["ACTIVE"]["card_ref"]
        conversation = create_conversation(self.arjun)["conversation_id"]
        turn = save_user_turn(self.arjun,conversation,input_type="text",text_or_transcript="Freeze my card",requested_output_mode="text")["turn_id"]
        pending = create_card_pending_action(self.arjun,ref,"freeze_card",conversation_id=conversation,original_turn_id=turn)
        for operation in ("freeze_card","unfreeze_card"):
            token = self.prepare(ref,operation)["confirmation_id"]
            self.confirm(ref,operation,token)
        with self.assertRaises(PendingActionConflict):
            confirm_card_pending_action(self.arjun,pending.confirmation_id,card_ref=ref,operation="freeze_card",confirmed=True,
                conversation_id=conversation,original_turn_id=turn)
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertEqual(len(self.security_audits()),2)


if __name__ == "__main__":
    unittest.main()
