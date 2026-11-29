"""Cookie-authenticated incident/replacement flows on isolated temporary databases."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from backend import main
from backend.test_card_operations import CardFixture
from services import database
from services.banking_service import get_card_details

ADDRESS={"address_line":"42 Synthetic Street","city":"Bengaluru","state":"Karnataka","postal_code":"560038"}


class WorkflowFixture(CardFixture):
    def setUp(self):
        super().setUp()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO cards(account_id,card_type,last_four,status,expiry_date) VALUES(1,'DEBIT','9004','EXPIRED','2020-01')")
            conn.commit()
        self.expired=next(card for card in get_card_details(1) if card['last_four']=='9004')

    def incident(self,category="LOST",ref=None):
        ref=ref or self.cards["ACTIVE"]["card_ref"]
        response=self.client.post(f"/api/v1/me/cards/{ref}/incidents",json={"category":category})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def decision(self,proposal,*,confirmed=True,address_confirmed=False,expected=200):
        response=self.client.post(f"/api/v1/me/cards/{proposal['card_ref']}/workflow-confirmations",json={
            "confirmation_id":proposal["confirmation_id"],"operation":proposal["operation"],
            "confirmed":confirmed,"address_confirmed":address_confirmed})
        self.assertEqual(response.status_code,expected,response.text)
        return response.json()

    def draft(self,reason="DAMAGED",ref=None,address=ADDRESS,key=None,expected=201):
        ref=ref or self.cards["ACTIVE"]["card_ref"]
        payload={"reason":reason,"idempotency_key":key or str(uuid4())}
        if address is not None:payload["delivery_address"]=address
        response=self.client.post(f"/api/v1/me/cards/{ref}/replacements",json=payload)
        self.assertEqual(response.status_code,expected,response.text)
        return response.json()

    def workflow_prepare(self,reference,operation,expected=200):
        response=self.client.post(f"/api/v1/me/card-replacements/{reference}/prepare",json={"operation":operation})
        self.assertEqual(response.status_code,expected,response.text)
        return response.json()

    def transition(self,reference,operation,*,address_confirmed=True):
        proposal=self.workflow_prepare(reference,operation)
        return self.decision(proposal,address_confirmed=address_confirmed)

    def detail(self,reference):
        response=self.client.get(f"/api/v1/me/card-replacements/{reference}")
        self.assertEqual(response.status_code,200,response.text)
        return response.json()


class IncidentTests(WorkflowFixture,unittest.TestCase):
    def test_lost_expired_card_is_blocked_without_allowing_unfreeze(self):
        ref=self.expired['card_ref']
        proposal=self.incident('LOST',ref)
        self.decision(proposal)
        self.assertEqual(self.card_status(ref),'BLOCKED')
        self.assertEqual(self.client.post(f'/api/v1/me/cards/{ref}/freeze-request',json={'freeze':False}).status_code,409)

    def test_lost_active_and_stolen_frozen_are_atomic_and_explicit(self):
        for category,initial in (("LOST","ACTIVE"),("STOLEN","FROZEN")):
            ref=self.cards[initial]["card_ref"]
            proposal=self.incident(category,ref)
            self.assertEqual(proposal["operation"],"block_card")
            self.assertIn("Permanent",proposal["message"])
            self.assertEqual(self.card_status(ref),initial)
            self.assertEqual(len(self.rows("SELECT * FROM card_incidents")),0 if category=="LOST" else 1)
            result=self.decision(proposal)["action_result"]["data"]
            self.assertEqual(result["status"],"BLOCKED")
            self.assertRegex(result["incident_ref"],r"^CIR-[A-F0-9]{24}$")
            row=self.rows("SELECT * FROM card_incidents WHERE incident_ref=?",(result["incident_ref"],))[0]
            self.assertEqual(row["block_operation_ref"],proposal["confirmation_id"])
            self.assertEqual(row["category"],category)
        self.assertEqual(len(self.security_audits()),2)

    def test_already_blocked_and_duplicate_reports_do_not_repeat_mutation_or_audit(self):
        ref=self.cards["BLOCKED"]["card_ref"]
        first=self.decision(self.incident("LOST",ref))["action_result"]["data"]
        audit_count=len(self.rows("SELECT * FROM audit_logs"))
        second=self.decision(self.incident("LOST",ref))["action_result"]["data"]
        self.assertEqual(first["incident_ref"],second["incident_ref"])
        self.assertEqual(len(self.rows("SELECT * FROM card_incidents")),1)
        self.assertEqual(len(self.rows("SELECT * FROM audit_logs")),audit_count)
        self.assertFalse(self.security_audits())
        self.assertEqual(self.card_status(ref),"BLOCKED")

    def test_damaged_reports_never_silently_block_and_decline_records_nothing(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        self.decision(self.incident("DAMAGED",ref),confirmed=False)
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))
        self.decision(self.incident("DAMAGED",ref))
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertFalse(self.security_audits())

    def test_expired_uses_backend_status_and_expiry_not_user_claim(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        self.assertEqual(self.client.post(f"/api/v1/me/cards/{ref}/incidents",json={"category":"EXPIRED"}).status_code,409)
        self.decision(self.incident("EXPIRED",self.expired["card_ref"]))
        self.assertEqual(self.card_status(self.expired["card_ref"]),"EXPIRED")
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE cards SET expiry_date='01/20' WHERE last_four='9001'")
            conn.commit()
        self.decision(self.incident("EXPIRED",ref))
        self.assertEqual(self.card_status(ref),"ACTIVE")

    def test_failed_block_or_incident_notification_rolls_back_every_success(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        proposal=self.incident("LOST",ref)
        for target in ("services.card_operations.create_card_security_notification",
                       "services.card_workflows.create_card_workflow_notification"):
            with patch(target,return_value=False):self.decision(proposal,expected=409)
            self.assertEqual(self.card_status(ref),"ACTIVE")
            self.assertFalse(self.rows("SELECT * FROM card_incidents"))
            self.assertFalse(self.security_audits())
            audits=self.rows("SELECT details FROM audit_logs WHERE action LIKE 'CARD_INCIDENT%'")
            self.assertTrue(all(json.loads(row['details'])['outcome']=='proposed' for row in audits))
        self.decision(proposal)

    def test_ownership_unknown_reference_and_history(self):
        for ref in (self.foreign["card_ref"],"VSC-"+"0"*24,"invalid"):
            self.assertEqual(self.client.post(f"/api/v1/me/cards/{ref}/incidents",json={"category":"LOST"}).status_code,404)
            self.assertEqual(self.client.get("/api/v1/me/card-incidents",params={"card_ref":ref}).status_code,404)
        self.decision(self.incident("DAMAGED"))
        self.assertEqual(len(self.client.get("/api/v1/me/card-incidents").json()["items"]),1)
        with TestClient(main.app) as other:
            self.login("priya",client=other)
            self.assertEqual(other.get("/api/v1/me/card-incidents").json()["items"],[])


class ReplacementTests(WorkflowFixture,unittest.TestCase):
    def test_confirmation_cannot_be_retargeted_to_another_replacement(self):
        first=self.draft();second=self.draft(ref=self.cards['FROZEN']['card_ref'])
        proposal=self.workflow_prepare(first['replacement_ref'],'submit_card_replacement')
        response=self.client.post(f"/api/v1/me/card-replacements/{second['replacement_ref']}/confirm",json={
            'confirmation_id':proposal['confirmation_id'],'operation':'submit_card_replacement',
            'confirmed':True,'address_confirmed':True})
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.detail(first['replacement_ref'])['status'],'PENDING_CONFIRMATION')
        self.assertEqual(self.detail(second['replacement_ref'])['status'],'DRAFT')

    def test_all_reasons_and_no_original_card_reactivation(self):
        cases=(("LOST",self.cards["ACTIVE"]["card_ref"]),("STOLEN",self.cards["FROZEN"]["card_ref"]),
               ("DAMAGED",self.foreign["card_ref"]),("EXPIRED",self.expired["card_ref"]))
        # Damaged uses a separate owned card, preserving the blocked originals above.
        for reason,ref in cases:
            if reason=="DAMAGED":
                self.draft(reason,ref,expected=404)
                continue
            if reason in {"LOST","STOLEN"}:self.decision(self.incident(reason,ref))
            draft=self.draft(reason,ref)
            self.assertEqual(draft["status"],"DRAFT")
            self.transition(draft["replacement_ref"],"submit_card_replacement")
            self.assertEqual(self.detail(draft["replacement_ref"])["status"],"REQUESTED")
            self.assertEqual(self.card_status(ref),"EXPIRED" if reason=="EXPIRED" else "BLOCKED")
        self.assertEqual(len(self.rows("SELECT * FROM cards")),5)

    def test_damaged_replacement_and_full_simulated_lifecycle(self):
        draft=self.draft()
        ref=draft["replacement_ref"]
        for operation,state in (("submit_card_replacement","REQUESTED"),("approve_card_replacement","APPROVED"),
                                ("dispatch_card_replacement","DISPATCHED"),("deliver_card_replacement","DELIVERED")):
            self.transition(ref,operation)
            row=self.detail(ref)
            self.assertEqual(row["status"],state)
            self.assertTrue(row["is_synthetic_demo"])
            self.assertIn("simulated",row["status_note"] if state=="DRAFT" else self.client.get(f"/api/v1/me/card-replacements/{ref}").text)
            self.assertEqual(self.card_status(draft["card_ref"]),"ACTIVE")
        self.assertEqual(len(self.rows("SELECT * FROM cards")),5)
        events=[e["event_type"] for e in self.detail(ref)["events"]]
        self.assertIn("REPLACEMENT_CONFIRMED",events)
        self.assertIn("REPLACEMENT_DELIVERED_SIMULATED",events)

    def test_lost_unblocked_or_unsupported_expiry_are_ineligible(self):
        self.draft("LOST",expected=409)
        self.draft("EXPIRED",expected=409)
        self.draft("DAMAGED",self.cards["BLOCKED"]["card_ref"],expected=409)
        self.assertFalse(self.rows("SELECT * FROM card_replacement_requests"))

    def test_missing_address_and_explicit_address_confirmation(self):
        draft=self.draft(address=None)
        ref=draft["replacement_ref"]
        self.assertTrue(draft["needs_address"])
        self.workflow_prepare(ref,"submit_card_replacement",expected=409)
        response=self.client.patch(f"/api/v1/me/card-replacements/{ref}/delivery-address",json={"delivery_address":ADDRESS})
        self.assertEqual(response.status_code,200,response.text)
        proposal=self.workflow_prepare(ref,"submit_card_replacement")
        self.decision(proposal,address_confirmed=False,expected=409)
        self.assertEqual(self.detail(ref)["status"],"PENDING_CONFIRMATION")
        self.decision(proposal,address_confirmed=True)
        self.assertTrue(self.detail(ref)["address_confirmed_at"])
        self.decision(proposal,address_confirmed=True,expected=409)

    def test_address_correction_invalidates_old_review(self):
        draft=self.draft(); ref=draft["replacement_ref"]
        old=self.workflow_prepare(ref,"submit_card_replacement")
        changed={**ADDRESS,"address_line":"99 Updated Synthetic Road"}
        self.assertEqual(self.client.patch(f"/api/v1/me/card-replacements/{ref}/delivery-address",json={"delivery_address":changed}).status_code,200)
        self.decision(old,address_confirmed=True,expected=409)
        self.assertEqual(self.detail(ref)["status"],"DRAFT")
        new=self.workflow_prepare(ref,"submit_card_replacement")
        self.decision(new,address_confirmed=True)
        self.assertEqual(self.detail(ref)["delivery_address"],changed)
        self.assertEqual(self.client.patch(f"/api/v1/me/card-replacements/{ref}/delivery-address",json={"delivery_address":ADDRESS}).status_code,409)

    def test_same_key_is_idempotent_but_different_active_requests_are_rejected(self):
        key=str(uuid4()); first=self.draft(key=key)
        self.assertEqual(first["replacement_ref"],self.draft(key=key)["replacement_ref"])
        self.draft(expected=409)
        self.draft(ref=self.cards["FROZEN"]["card_ref"],key=key,expected=409)
        self.assertEqual(len(self.rows("SELECT * FROM card_replacement_requests")),1)

    def test_cross_customer_request_detail_address_and_confirm_do_not_leak(self):
        self.draft(ref=self.foreign["card_ref"],expected=404)
        draft=self.draft(); ref=draft["replacement_ref"]
        proposal=self.workflow_prepare(ref,"submit_card_replacement")
        with TestClient(main.app) as other:
            self.login("priya",client=other)
            self.assertEqual(other.get(f"/api/v1/me/card-replacements/{ref}").status_code,404)
            self.assertEqual(other.get("/api/v1/me/card-replacements").json()["items"],[])
            self.assertEqual(other.patch(f"/api/v1/me/card-replacements/{ref}/delivery-address",json={"delivery_address":ADDRESS}).status_code,404)
            self.assertEqual(other.post(f"/api/v1/me/card-replacements/{ref}/prepare",json={"operation":"submit_card_replacement"}).status_code,404)
        self.assertEqual(self.detail(ref)["status"],"PENDING_CONFIRMATION")

    def test_cancellation_rejection_and_forbidden_terminal_transitions(self):
        for operation in ("cancel_card_replacement","reject_card_replacement"):
            draft=self.draft(); ref=draft["replacement_ref"]
            self.transition(ref,"submit_card_replacement")
            self.transition(ref,operation)
            for next_op in ("submit_card_replacement","approve_card_replacement","dispatch_card_replacement","deliver_card_replacement"):
                self.workflow_prepare(ref,next_op,expected=409)
            self.assertEqual(self.detail(ref)["status"],"CANCELLED" if operation.startswith("cancel") else "REJECTED")

    def test_notification_failure_rolls_back_request_and_success_events(self):
        draft=self.draft(); ref=draft["replacement_ref"]
        proposal=self.workflow_prepare(ref,"submit_card_replacement")
        with patch("services.card_workflows.create_card_workflow_notification",return_value=False):
            self.decision(proposal,address_confirmed=True,expected=409)
        self.assertEqual(self.detail(ref)["status"],"PENDING_CONFIRMATION")
        self.assertFalse(any(e["event_type"]=="REPLACEMENT_REQUESTED" for e in self.detail(ref)["events"]))
        self.decision(proposal,address_confirmed=True)

    def test_concurrent_same_key_creates_one_draft(self):
        ref=self.cards["ACTIVE"]["card_ref"]; key=str(uuid4()); cookies=dict(self.client.cookies)
        def create(_):
            with TestClient(main.app) as client:
                client.cookies.update(cookies)
                result=client.post(f"/api/v1/me/cards/{ref}/replacements",json={"reason":"DAMAGED","idempotency_key":key,"delivery_address":ADDRESS})
                return result.status_code,result.json()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(create,range(2)))
        self.assertEqual([r[0] for r in results],[201,201])
        self.assertEqual(len({r[1]["replacement_ref"] for r in results}),1)
        self.assertEqual(len(self.rows("SELECT * FROM card_replacement_requests")),1)

    def test_authentication_and_revocation(self):
        draft=self.draft(); ref=draft["replacement_ref"]; card=draft["card_ref"]
        proposal=self.workflow_prepare(ref,"submit_card_replacement")
        self.assertEqual(self.client.delete("/api/v1/auth/demo/session").status_code,200)
        for path in ("/card-incidents","/card-replacements",f"/card-replacements/{ref}"):
            self.assertEqual(self.client.get("/api/v1/me"+path).status_code,401)
        self.decision(proposal,address_confirmed=True,expected=401)
        self.login()
        self.decision(proposal,address_confirmed=True,expected=404)

    def test_complete_allowed_and_forbidden_lifecycle_matrix(self):
        allowed={
            "submit_card_replacement":({"DRAFT","PENDING_CONFIRMATION"},"REQUESTED"),
            "cancel_card_replacement":({"DRAFT","PENDING_CONFIRMATION","REQUESTED","APPROVED"},"CANCELLED"),
            "approve_card_replacement":({"REQUESTED"},"APPROVED"),
            "dispatch_card_replacement":({"APPROVED"},"DISPATCHED"),
            "deliver_card_replacement":({"DISPATCHED"},"DELIVERED"),
            "reject_card_replacement":({"REQUESTED","APPROVED"},"REJECTED"),
        }
        for source in ("DRAFT","PENDING_CONFIRMATION","REQUESTED","APPROVED","DISPATCHED","DELIVERED","REJECTED","CANCELLED"):
            for operation,(sources,target) in allowed.items():
                with self.subTest(source=source,operation=operation):
                    draft=self.draft(); ref=draft["replacement_ref"]
                    with contextlib.closing(database.get_connection()) as conn:
                        conn.execute("UPDATE card_replacement_requests SET status=? WHERE replacement_ref=?",(source,ref));conn.commit()
                    count=len(self.rows("SELECT * FROM audit_logs"))
                    proposal=self.workflow_prepare(ref,operation,expected=200 if source in sources else 409)
                    if source in sources:
                        self.decision(proposal,address_confirmed=True)
                        self.assertEqual(self.detail(ref)["status"],target)
                        self.decision(proposal,address_confirmed=True,expected=409)
                    else:
                        self.assertEqual(self.detail(ref)["status"],source)
                        self.assertEqual(len(self.rows("SELECT * FROM audit_logs")),count)
                    self.assertEqual(self.card_status(draft["card_ref"]),"ACTIVE")
                    with contextlib.closing(database.get_connection()) as conn:
                        conn.execute("UPDATE card_replacement_requests SET status='CANCELLED' WHERE replacement_ref=?",(ref,));conn.commit()

    def test_only_owner_submitted_address_is_offered_and_still_needs_confirmation(self):
        self.submitted(principal=self.priya,submit=True)
        no_address=self.draft(address=None)
        self.assertTrue(no_address["needs_address"])
        self.transition(no_address["replacement_ref"],"cancel_card_replacement")
        self.submitted(principal=self.arjun,submit=True)
        saved=self.draft(address=None)
        self.assertEqual(saved["address_source"],"CUSTOMER_SUBMITTED_APPLICATION")
        self.assertFalse(saved["needs_address"])
        proposal=self.workflow_prepare(saved["replacement_ref"],"submit_card_replacement")
        self.decision(proposal,address_confirmed=False,expected=409)
        self.decision(proposal,address_confirmed=True)

    def test_audit_and_notifications_do_not_contain_delivery_address(self):
        private={**ADDRESS,"address_line":"99 Confidential Synthetic Avenue"}
        draft=self.draft(address=private)
        self.transition(draft["replacement_ref"],"submit_card_replacement")
        serialized=json.dumps(self.rows("SELECT action,details FROM audit_logs")+self.rows("SELECT title,message,metadata_json FROM notifications"))
        for value in private.values():self.assertNotIn(value,serialized)
        event=self.detail(draft["replacement_ref"])["events"][-1]
        for key in ("actor","previous_state","new_state","outcome","occurred_at"):
            self.assertIn(key,event)

    def test_concurrent_distinct_keys_allow_only_one_active_request(self):
        ref=self.cards["ACTIVE"]["card_ref"];cookies=dict(self.client.cookies)
        def create(_):
            with TestClient(main.app) as client:
                client.cookies.update(cookies)
                return client.post(f"/api/v1/me/cards/{ref}/replacements",json={"reason":"DAMAGED","idempotency_key":str(uuid4()),"delivery_address":ADDRESS}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(create,range(2)))
        self.assertEqual(sorted(results),[201,409])
        self.assertEqual(len(self.rows("SELECT * FROM card_replacement_requests")),1)


if __name__ == "__main__":unittest.main()
