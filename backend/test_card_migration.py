"""Existing support confirmations survive the card schema upgrade atomically."""
import contextlib
import sqlite3
import unittest
from unittest.mock import Mock

from backend.test_card_operations import CardFixture
from services import database
from services.conversation_service import create_conversation, save_user_turn
from services.pending_action_service import create_pending_action, confirm_pending_action
from backend.api_models import ConfirmationRequest


class CardMigrationTests(CardFixture, unittest.TestCase):
    def legacy_store(self, *, old_session_schema=False):
        cid=create_conversation(self.arjun)["conversation_id"]
        turn=save_user_turn(self.arjun,cid,input_type="text",text_or_transcript="Create a support ticket",requested_output_mode="text")["turn_id"]
        proposal=create_pending_action(self.arjun,cid,turn,{"action_type":"create_support_ticket",
            "category":"digital_banking","priority":"MEDIUM","subject":"Synthetic sign-in issue"})
        with contextlib.closing(database.get_connection()) as conn:
            before=dict(conn.execute("SELECT * FROM pending_actions WHERE confirmation_id = ?",(str(proposal.confirmation_id),)).fetchone())
            context_columns="" if old_session_schema else "session_id TEXT NOT NULL, original_turn_id TEXT NOT NULL,"
            conn.execute(f"""CREATE TABLE legacy_pending (
                confirmation_id TEXT PRIMARY KEY, customer_key TEXT NOT NULL,
                {context_columns} conversation_id TEXT NOT NULL,
                action_type TEXT NOT NULL CHECK(action_type = 'create_support_ticket'),
                action_json TEXT NOT NULL,status TEXT NOT NULL, created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, consumed_at TEXT, result_ticket_ref TEXT)""")
            columns=[r[1] for r in conn.execute("PRAGMA table_info(legacy_pending)")]
            names=",".join(columns)
            conn.execute(f"INSERT INTO legacy_pending({names}) SELECT {names} FROM pending_actions")
            conn.execute("DROP TABLE pending_actions")
            conn.execute("ALTER TABLE legacy_pending RENAME TO pending_actions")
            conn.commit()
        return proposal,before

    def test_upgrade_preserves_support_confirmation_and_customer_card_data(self):
        proposal,before=self.legacy_store()
        customers=self.rows("SELECT * FROM customers")
        cards=self.rows("SELECT * FROM cards")
        database.initialize_database()
        database.initialize_database()
        after=self.rows("SELECT * FROM pending_actions WHERE confirmation_id = ?",(str(proposal.confirmation_id),))[0]
        self.assertEqual(before,after)
        self.assertEqual(self.rows("SELECT * FROM customers"),customers)
        self.assertEqual(self.rows("SELECT * FROM cards"),cards)
        request=ConfirmationRequest(confirmed=True,conversation_id=proposal.conversation_id,
            original_turn_id=proposal.original_turn_id,action_type="create_support_ticket")
        self.assertEqual(confirm_pending_action(self.arjun,proposal.confirmation_id,request).status,"executed")
        self.assertEqual(len(self.rows("SELECT * FROM support_cases")),1)

    def test_older_unbound_rows_are_retained_but_expired(self):
        proposal,_=self.legacy_store(old_session_schema=True)
        database.initialize_database()
        row=self.rows("SELECT * FROM pending_actions WHERE confirmation_id = ?",(str(proposal.confirmation_id),))[0]
        self.assertEqual(row["status"],"expired")
        self.assertEqual(row["action_json"],"{}")
        self.assertIsNone(row["session_id"])
        self.assertIsNone(row["original_turn_id"])

    def test_failed_upgrade_rolls_back_schema_and_rows(self):
        proposal,before=self.legacy_store()
        with contextlib.closing(database.get_connection()) as conn:
            wrapped=Mock(wraps=conn)
            def execute(sql,*args):
                if sql.startswith("ALTER TABLE pending_actions_card_upgrade RENAME"):
                    raise sqlite3.OperationalError("Synthetic upgrade failure")
                return conn.execute(sql,*args)
            wrapped.execute.side_effect=execute
            with self.assertRaises(sqlite3.OperationalError): database._upgrade_card_pending_actions(wrapped)
            row=dict(conn.execute("SELECT * FROM pending_actions WHERE confirmation_id = ?",(str(proposal.confirmation_id),)).fetchone())
            self.assertEqual({k:before[k] for k in row},row)
            self.assertFalse(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'pending_actions_card_upgrade'").fetchone())
            database._upgrade_card_pending_actions(conn)
            conn.commit()


if __name__ == "__main__": unittest.main()
