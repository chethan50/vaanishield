"""Task 1 pending actions and existing rows survive the Task 2 schema extension."""
import contextlib
import json
import unittest
from uuid import uuid4

from backend.test_card_operations import CardFixture
from services import database
from services.pending_action_service import create_card_pending_action,confirm_card_pending_action


class WorkflowMigrationTests(CardFixture,unittest.TestCase):
    def test_task1_card_confirmation_context_is_preserved_and_executable_after_upgrade(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        proposal=create_card_pending_action(self.arjun,ref,"freeze_card")
        with contextlib.closing(database.get_connection()) as conn:
            # Reproduce the deployed Task 1 constraints while retaining its exact action context.
            conn.execute("""CREATE TABLE foundation_pending (
                confirmation_id TEXT PRIMARY KEY,customer_key TEXT NOT NULL,session_id TEXT,
                conversation_id TEXT,original_turn_id TEXT,action_type TEXT NOT NULL CHECK(action_type IN
                ('create_support_ticket','freeze_card','unfreeze_card','block_card')),
                action_json TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
                consumed_at TEXT,result_ticket_ref TEXT,action_context TEXT)""")
            columns=','.join(r['name'] for r in conn.execute('PRAGMA table_info(foundation_pending)'))
            conn.execute(f"INSERT INTO foundation_pending({columns}) SELECT {columns} FROM pending_actions")
            # Older card payloads have no incident/replacement fields.
            row=dict(conn.execute("SELECT * FROM foundation_pending").fetchone())
            action=json.loads(row['action_json'])
            old={key:action[key] for key in ('action_type','card_ref','expected_status','state_version')}
            conn.execute('UPDATE foundation_pending SET action_json=?',(json.dumps(old),))
            conn.execute('DROP TABLE pending_actions')
            conn.execute('ALTER TABLE foundation_pending RENAME TO pending_actions')
            conn.commit()
            before=dict(conn.execute('SELECT * FROM pending_actions').fetchone())
            customers=[dict(r) for r in conn.execute('SELECT * FROM customers')]
            cards=[dict(r) for r in conn.execute('SELECT * FROM cards')]
        database.initialize_database();database.initialize_database()
        self.assertEqual(self.rows('SELECT * FROM pending_actions')[0],before)
        self.assertEqual(self.rows('SELECT * FROM customers'),customers)
        self.assertEqual(self.rows('SELECT * FROM cards'),cards)
        result=confirm_card_pending_action(self.arjun,proposal['confirmation_id'],card_ref=ref,operation='freeze_card',confirmed=True)
        self.assertEqual(result.status,'executed')
        self.assertEqual(result.action_result.data['status'],'FROZEN')

    def test_initializer_preserves_incident_replacement_and_event_rows(self):
        from services import card_workflows
        ref=self.cards['BLOCKED']['card_ref']
        proposal=card_workflows.propose_incident(self.arjun,ref,'LOST')
        confirm_card_pending_action(self.arjun,proposal['confirmation_id'],card_ref=ref,operation=proposal['operation'],confirmed=True)
        card_workflows.create_replacement(self.arjun,ref,'LOST',uuid4())
        tables=('card_incidents','card_replacement_requests','card_replacement_events','pending_actions')
        before={table:self.rows('SELECT * FROM '+table) for table in tables}
        database.initialize_database();database.initialize_database()
        for table in tables:self.assertEqual(self.rows('SELECT * FROM '+table),before[table])
        with contextlib.closing(database.get_connection()) as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])


if __name__=='__main__':unittest.main()
