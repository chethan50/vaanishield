"""Issue C cancellation/status boundaries on fresh disposable databases."""

import contextlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from services import conversation_service, database, seed_data
from services.account_management_assistant import account_security_control_turn
from services.account_security_service import (
    AccountSecurityConflict, cancel_account_status_change, read_security_status,
)
from services.assistant_service import AssistantOrchestrator
from services.banking_service import get_account_balance
from services.llm_adapters import MockLLMProvider
from services.pending_action_service import PendingActionConflict, confirm_pending_action
from services.principal import CustomerPrincipal


class AccountSecurityCancellationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / 'account-security.sqlite3'
        for target in (database, seed_data):
            patcher = patch.object(target, 'DB_PATH', path, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        seed_data.seed_database(reset=True)
        self.arjun = self.principal('demo-arjun')
        self.priya = self.principal('demo-priya')
        self.conversation = conversation_service.create_conversation(self.arjun)['conversation_id']
        self.other_conversation = conversation_service.create_conversation(self.arjun)['conversation_id']
        self.priya_conversation = conversation_service.create_conversation(self.priya)['conversation_id']
        self.account_ref = get_account_balance('demo-arjun')[0]['account_ref']
        self.agent = AssistantOrchestrator(llm_provider=MockLLMProvider([]))

    @staticmethod
    def principal(key):
        now = datetime.now(timezone.utc)
        return CustomerPrincipal(key, uuid4(), now-timedelta(minutes=1), now+timedelta(minutes=30))

    def turn(self, text, *, principal=None, conversation=None):
        return self.agent.process_turn(principal or self.arjun, AssistantTurnRequest(
            conversation_id=conversation or self.conversation, client_turn_id=uuid4(),
            input_mode='text', output_mode='text', text=text,
        ))

    def proposal(self, **kwargs):
        response = self.turn('Freeze my account.', **kwargs)
        self.assertIsNotNone(response.pending_action, response.assistant_text)
        return response.pending_action

    def row(self, pending):
        with contextlib.closing(database.get_connection()) as conn:
            return dict(conn.execute('SELECT * FROM pending_actions WHERE confirmation_id=?',
                                     (str(pending.confirmation_id),)).fetchone())

    def account_status(self):
        return read_security_status(self.arjun)['items'][0]['status']

    def snapshot(self):
        with contextlib.closing(database.get_connection()) as conn:
            return list(conn.iterdump())

    def financial_snapshot(self):
        with contextlib.closing(database.get_connection()) as conn:
            return {table: [tuple(row) for row in conn.execute('SELECT * FROM '+table)]
                    for table in ('accounts','cards','transactions','pending_actions','account_security_audit_logs')}

    def confirm(self, pending, *, confirmed=True, principal=None, conversation=None):
        fields = {'account_ref': pending.action.account_ref} if pending.action.action_type in {
            'freeze_account','unfreeze_account'
        } else {'card_ref': pending.action.card_ref}
        return confirm_pending_action(principal or self.arjun, pending.confirmation_id, ConfirmationRequest(
            confirmed=confirmed, conversation_id=conversation or pending.conversation_id,
            original_turn_id=pending.original_turn_id, action_type=pending.action.action_type, **fields,
        ))

    def test_freeze_creates_one_pending_action_and_no_account_change(self):
        pending = self.proposal()
        self.assertEqual(pending.action.action_type, 'freeze_account')
        self.assertEqual(self.row(pending)['status'], 'pending')
        self.assertEqual(self.account_status(), 'ACTIVE')
        with contextlib.closing(database.get_connection()) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM pending_actions').fetchone()[0], 1)

    def test_all_explicit_cancellation_phrases_decline_without_freezing(self):
        for text in ('Cancel that.', "I don't want to freeze my account.",
                     "Forget it, don't proceed.", 'Stop this request.', 'Cancel the pending freeze.',
                     "No, don't freeze my account."):
            with self.subTest(text=text):
                pending = self.proposal()
                response = self.turn(text)
                self.assertIsNone(response.pending_action)
                self.assertIn('cancel', response.assistant_text.lower())
                row = self.row(pending)
                self.assertEqual(row['status'], 'declined')
                self.assertEqual(row['action_json'], '{}')
                self.assertIsNotNone(row['consumed_at'])
                self.assertEqual(self.account_status(), 'ACTIVE')

    def test_cancel_then_freeze_status_query_returns_active_and_no_new_pending(self):
        pending = self.proposal()
        self.turn('Cancel that.')
        before = self.financial_snapshot()
        for prompt in ('Is my account frozen?', "What is my account's current status?",
                       'Has my account freeze request been completed?', 'Is my account locked?'):
            with self.subTest(prompt=prompt):
                response = self.turn(prompt)
                self.assertIsNone(response.pending_action)
                self.assertIn('ACTIVE', response.assistant_text)
                self.assertEqual([r.tool_name for r in response.tool_results], ['get_security_status'])
                self.assertEqual(before, self.financial_snapshot())
        self.assertEqual(self.row(pending)['status'], 'declined')

    def test_status_during_pending_request_is_read_only_and_preserves_token(self):
        pending = self.proposal()
        before = self.snapshot()
        text, tools, action = account_security_control_turn(
            self.arjun, 'Has my account freeze request been completed?', 'en-IN', conversation_id=self.conversation,
        )
        self.assertIn('ACTIVE', text)
        self.assertIn('PENDING', text)
        self.assertIsNone(action)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.row(pending)['status'], 'pending')

    def test_status_does_not_create_refs_or_expire_other_pending_actions(self):
        pending = self.proposal()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('UPDATE pending_actions SET expires_at=? WHERE confirmation_id=?',
                         ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),str(pending.confirmation_id)))
            conn.execute('DELETE FROM account_public_refs WHERE account_ref=?', (self.account_ref,))
            conn.commit()
        before = self.snapshot()
        data = read_security_status(self.arjun, conversation_id=self.conversation)
        self.assertEqual(data['items'][0]['status'], 'ACTIVE')
        self.assertIsNone(data['items'][0]['account_ref'])
        self.assertEqual(data['request_status'], 'expired')
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.row(pending)['status'], 'pending')

    def test_cancelled_confirmation_cannot_execute_or_be_declined_again(self):
        pending = self.proposal()
        self.turn('Cancel that.')
        for confirmed in (True, False, True):
            with self.subTest(confirmed=confirmed), self.assertRaises(PendingActionConflict):
                self.confirm(pending, confirmed=confirmed)
        self.assertEqual(self.row(pending)['status'], 'declined')
        self.assertEqual(self.account_status(), 'ACTIVE')

    def test_repeated_cancellation_is_idempotent(self):
        pending = self.proposal()
        self.turn('Cancel that.')
        before = self.financial_snapshot()
        response = self.turn('Cancel that.')
        self.assertIn('cancel', response.assistant_text.lower())
        self.assertIsNone(response.pending_action)
        self.assertEqual(before, self.financial_snapshot())
        self.assertEqual(self.row(pending)['status'], 'declined')

    def test_explicit_decline_text_consumes_only_current_action(self):
        for text in ('No.', 'Decline that.', 'Do not confirm.'):
            with self.subTest(text=text):
                pending = self.proposal()
                response = self.turn(text)
                self.assertEqual(self.row(pending)['status'], 'declined')
                self.assertIsNone(response.pending_action)
                self.assertEqual(self.account_status(), 'ACTIVE')

    def test_decline_after_supersession_cannot_leave_older_token_executable(self):
        first = self.proposal()
        second = self.proposal()
        self.assertNotEqual(first.confirmation_id, second.confirmation_id)
        self.assertEqual(self.row(first)['status'], 'declined')
        self.assertEqual(self.row(first)['action_json'], '{}')
        self.assertEqual(self.confirm(second, confirmed=False).status, 'declined')
        for action in (first, second):
            with self.assertRaises(PendingActionConflict):
                self.confirm(action)
        self.assertEqual(self.account_status(), 'ACTIVE')

    def test_exact_reference_does_not_cancel_unrelated_card_proposal(self):
        account = self.proposal()
        card = self.turn('Block my debit card.').pending_action
        self.assertIsNotNone(card)
        before = self.row(card)
        response = self.turn('Cancel the pending freeze '+str(account.confirmation_id))
        self.assertIn('cancel', response.assistant_text.lower())
        self.assertEqual(self.row(account)['status'], 'declined')
        self.assertEqual(before, self.row(card))
        self.assertEqual(self.confirm(card).status, 'executed')

    def test_generic_cancel_does_not_reach_behind_unrelated_latest_proposal(self):
        account = self.proposal()
        card = self.turn('Block my debit card.').pending_action
        before = self.financial_snapshot()
        self.assertIsNone(cancel_account_status_change(self.arjun, conversation_id=self.conversation))
        self.assertEqual(before, self.financial_snapshot())
        self.assertEqual(self.row(account)['status'], 'pending')
        self.assertEqual(self.row(card)['status'], 'pending')

    def test_decline_does_not_expire_or_cancel_an_unrelated_conversation(self):
        other = self.proposal(conversation=self.other_conversation)
        current = self.proposal()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('UPDATE pending_actions SET expires_at=? WHERE confirmation_id=?',
                         ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),str(other.confirmation_id)))
            conn.commit()
        before = self.row(other)
        self.assertEqual(self.confirm(current, confirmed=False).status, 'declined')
        self.assertEqual(before, self.row(other))

    def test_different_customer_cannot_cancel_owned_action(self):
        pending = self.proposal()
        before = self.row(pending)
        response = self.turn('Cancel the pending freeze '+str(pending.confirmation_id),
                             principal=self.priya, conversation=self.priya_conversation)
        self.assertIn('No matching', response.assistant_text)
        self.assertEqual(before, self.row(pending))
        self.assertIsNone(cancel_account_status_change(self.priya, conversation_id=self.conversation,
                                                     confirmation_id=pending.confirmation_id))

    def test_different_conversation_or_session_cannot_cancel(self):
        pending = self.proposal()
        before = self.row(pending)
        for principal, conversation in ((self.arjun,self.other_conversation),
                                        (self.principal('demo-arjun'),self.conversation)):
            with self.subTest(conversation=conversation,session=principal.session_id):
                self.assertIsNone(cancel_account_status_change(principal,conversation_id=conversation,
                                                               confirmation_id=pending.confirmation_id))
                self.assertEqual(before,self.row(pending))

    def test_fresh_freeze_after_cancel_still_requires_confirmation(self):
        first = self.proposal()
        self.turn('Cancel that.')
        second = self.proposal()
        self.assertEqual(self.account_status(), 'ACTIVE')
        self.assertNotEqual(first.confirmation_id, second.confirmation_id)
        self.assertEqual(self.row(first)['status'], 'declined')
        self.assertEqual(self.row(second)['status'], 'pending')
        self.assertEqual(self.confirm(second).status, 'executed')
        self.assertEqual(self.account_status(), 'FROZEN')

    def test_lock_alias_uses_existing_freeze_confirmation_boundary(self):
        response = self.turn('Lock my account.')
        self.assertIsNotNone(response.pending_action)
        self.assertEqual(response.pending_action.action.action_type, 'freeze_account')
        self.assertEqual(self.account_status(), 'ACTIVE')
        self.confirm(response.pending_action)
        self.assertEqual(self.account_status(), 'FROZEN')
        unlock = self.turn('Unlock my account.')
        self.assertEqual(unlock.pending_action.action.action_type, 'unfreeze_account')
        self.assertEqual(self.account_status(), 'FROZEN')

    def test_card_block_status_is_read_only_before_and_after_confirm(self):
        before = self.financial_snapshot()
        status = self.turn('Is my card blocked?')
        self.assertIsNone(status.pending_action)
        self.assertEqual(before, self.financial_snapshot())
        block = self.turn('Block my debit card.').pending_action
        self.assertIsNotNone(block)
        self.confirm(block)
        before = self.financial_snapshot()
        status = self.turn('Has my debit card block request been completed?')
        self.assertIsNone(status.pending_action)
        self.assertIn('BLOCKED', status.assistant_text)
        self.assertEqual(before, self.financial_snapshot())

    def test_revoked_and_expired_actors_cannot_cancel_or_query(self):
        pending = self.proposal()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('INSERT INTO revoked_sessions(session_id,customer_key,revoked_at,expires_at) VALUES(?,?,?,?)',
                         (str(self.arjun.session_id),'demo-arjun',datetime.now(timezone.utc).isoformat(),'2030-01-01'))
            conn.commit()
        before = self.financial_snapshot()
        expired = CustomerPrincipal('demo-arjun',uuid4(),datetime.now(timezone.utc)-timedelta(hours=2),
                                    datetime.now(timezone.utc)-timedelta(hours=1))
        for actor in (self.arjun,expired):
            for operation in (lambda: cancel_account_status_change(actor,conversation_id=self.conversation),
                              lambda: read_security_status(actor)):
                with self.assertRaises(PermissionError):
                    operation()
        self.assertEqual(before,self.financial_snapshot())
        self.assertEqual(self.row(pending)['status'],'pending')

    def test_cancellation_racing_confirmation_has_only_one_terminal_winner(self):
        pending = self.proposal()
        def cancel():
            try:
                return cancel_account_status_change(self.arjun,conversation_id=self.conversation)
            except AccountSecurityConflict:
                return None
        def confirm():
            try:
                return self.confirm(pending)
            except PendingActionConflict:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(cancel),pool.submit(confirm)]
            results = [f.result() for f in futures]
        row = self.row(pending)
        self.assertIn(row['status'], {'declined','executed'})
        self.assertEqual(row['action_json'],'{}')
        if row['status']=='declined':
            self.assertEqual(self.account_status(),'ACTIVE')
            self.assertIsNone(results[1])
        else:
            self.assertEqual(self.account_status(),'FROZEN')
            self.assertIsNone(results[0])

    def test_other_account_in_same_conversation_remains_executable(self):
        first = self.proposal()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO accounts(customer_id,account_number,account_type,balance,status) VALUES(1,'new-owned-test','CURRENT',100,'ACTIVE')")
            conn.commit()
        second_ref = next(row['account_ref'] for row in get_account_balance('demo-arjun') if row['account_ref']!=self.account_ref)
        second = self.turn('Freeze my account '+second_ref).pending_action
        self.assertIsNotNone(second)
        before = self.row(second)
        self.turn('Cancel the pending freeze '+str(first.confirmation_id))
        self.assertEqual(self.row(first)['status'],'declined')
        self.assertEqual(before,self.row(second))
        self.assertEqual(self.confirm(second).status,'executed')

    def test_cancel_unfreeze_preserves_frozen_account_and_blocks_stale_token(self):
        self.confirm(self.proposal())
        unfreeze = self.turn('Unfreeze my account.').pending_action
        self.assertIsNotNone(unfreeze)
        self.turn("Forget it, don't proceed.")
        self.assertEqual(self.row(unfreeze)['status'],'declined')
        self.assertEqual(self.account_status(),'FROZEN')
        with self.assertRaises(PendingActionConflict):
            self.confirm(unfreeze)

    def test_status_with_full_card_number_preserves_existing_privacy_guard(self):
        before = self.financial_snapshot()
        response = self.turn('Is my card blocked? 4111111111111111')
        self.assertIsNone(response.pending_action)
        self.assertEqual(response.tool_results,[])
        self.assertIn('last four',response.assistant_text)
        self.assertEqual(before,self.financial_snapshot())

    def test_negative_freeze_without_pending_request_does_not_create_a_proposal(self):
        before = self.financial_snapshot()
        for prompt in ("I don't want to freeze my account.","No, don't freeze my account."):
            response = self.turn(prompt)
            self.assertIsNone(response.pending_action)
            self.assertIn('No matching pending',response.assistant_text)
            self.assertEqual(before,self.financial_snapshot())

    def test_cancel_current_account_selection_does_not_reuse_an_older_declined_action(self):
        old = self.proposal()
        self.turn('Cancel that.')
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO accounts(customer_id,account_number,account_type,balance,status) VALUES(1,'another-savings','SAVINGS',100,'ACTIVE')")
            conn.commit()
        selection = self.turn('Freeze my savings account.')
        self.assertIsNone(selection.pending_action)
        self.assertIn('multiple matching',selection.assistant_text)
        expired = CustomerPrincipal('demo-arjun',uuid4(),datetime.now(timezone.utc)-timedelta(hours=2),
                                    datetime.now(timezone.utc)-timedelta(hours=1))
        with self.assertRaises(PermissionError):
            account_security_control_turn(expired,'Cancel that.','en-IN',conversation_id=self.conversation)
        cancelled = self.turn('Cancel that.')
        self.assertIn('pending account selection',cancelled.assistant_text)
        self.assertIsNone(cancelled.pending_action)
        self.assertEqual(self.row(old)['status'],'declined')
        with contextlib.closing(database.get_connection()) as conn:
            self.assertEqual(conn.execute("SELECT status FROM account_clarifications WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1",(self.conversation,)).fetchone()[0],'cancelled')
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pending_actions WHERE status='pending'").fetchone()[0],0)
