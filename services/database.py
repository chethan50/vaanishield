
import hashlib
import hmac
import logging
import os
import sqlite3
import secrets
import uuid
from pathlib import Path
from dotenv import load_dotenv
from services.assistant_diagnostics import stage
from services.database_test_isolation import install, default_database, test_execution, validate_database_path

install()

load_dotenv(override=False)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


def _resolve_runtime_database_path() -> Path:
    default_path = default_database(DATA_DIR / "vaanishield.db")
    if test_execution():
        return default_path
    demo_raw = os.getenv("VAANISHIELD_DEMO_DB_PATH", "").strip()
    if not demo_raw:
        return default_path
    demo_path = Path(demo_raw).expanduser().resolve()
    data_dir_resolved = DATA_DIR.resolve()
    if demo_path == data_dir_resolved or data_dir_resolved in demo_path.parents:
        raise ValueError("VAANISHIELD_DEMO_DB_PATH must point outside the workspace data directory.")
    return demo_path


DB_PATH = _resolve_runtime_database_path()

# Stable, non-sequential identities for the synthetic demo customers.
DEMO_CUSTOMER_KEYS = {
    "arjun@example.com": "demo-arjun",
    "priya@example.com": "demo-priya",
    "rahul@example.com": "demo-rahul",
}

DEMO_CUSTOMER_PASSWORD_ENV = {
    "demo-arjun": "VAANISHIELD_DEMO_ARJUN_PASSWORD",
    "demo-priya": "VAANISHIELD_DEMO_PRIYA_PASSWORD",
    "demo-rahul": "VAANISHIELD_DEMO_RAHUL_PASSWORD",
}


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash password using PBKDF2-SHA256 with 100,000 iterations."""
    if salt is None:
        salt = os.urandom(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"pbkdf2_sha256$100000${salt.hex()}${key.hex()}"


def is_valid_password_hash(password_hash: str | None) -> bool:
    """Return True only when password_hash is a structurally valid PBKDF2-SHA256 hash."""
    if not isinstance(password_hash, str) or not password_hash.strip():
        return False
    parts = password_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        if iterations < 100_000:
            return False
        salt = bytes.fromhex(parts[2])
        expected_key = bytes.fromhex(parts[3])
    except ValueError:
        return False
    return len(salt) >= 16 and len(expected_key) == 32


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verify plain password against PBKDF2-SHA256 hash using constant-time comparison."""
    if not password or not is_valid_password_hash(password_hash):
        return False
    try:
        parts = password_hash.split("$")
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_key = bytes.fromhex(parts[3])
        key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(key, expected_key)
    except Exception:
        return False


def _is_production_environment() -> bool:
    for env_var in ("VAANISHIELD_ENV", "ENVIRONMENT", "APP_ENV"):
        value = os.getenv(env_var, "").strip().lower()
        if value:
            return value in {"production", "prod"}
    return False


def demo_conveniences_allowed() -> bool:
    """Demo passwords and on-screen synthetic OTPs: on locally, and in production
    only for a public demo on synthetic data (VAANISHIELD_PUBLIC_DEMO=true)."""
    if not _is_production_environment():
        return True
    return os.getenv("VAANISHIELD_PUBLIC_DEMO", "").strip().lower() in {"1", "true", "yes", "on"}


def get_configured_demo_password_hash(customer_key: str) -> str | None:
    """Build a PBKDF2-SHA256 hash when an explicit local demo password env var is set."""
    env_var = DEMO_CUSTOMER_PASSWORD_ENV.get(customer_key)
    if not env_var:
        return None
    if not demo_conveniences_allowed():
        logger.info(
            "demo_password_skipped customer_key=%s reason=production_environment",
            customer_key,
        )
        return None
    raw_secret = os.getenv(env_var, "")
    if not raw_secret or not raw_secret.strip():
        logger.warning(
            "demo_password_not_configured customer_key=%s env_var=%s",
            customer_key,
            env_var,
        )
        return None
    return hash_password(raw_secret.strip())


class _TimedCursor(sqlite3.Cursor):
    def fetchone(self):
        with stage("database_fetch"):
            return super().fetchone()

    def fetchall(self):
        with stage("database_fetch"):
            return super().fetchall()


class _TimedConnection(sqlite3.Connection):
    def execute(self, sql, parameters=(), /):
        # Timing metadata deliberately excludes SQL and bound customer values.
        operation = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else "OTHER"
        if operation not in {"SELECT", "INSERT", "UPDATE", "DELETE", "PRAGMA"}:
            operation = "OTHER"
        with stage("database_query", operation=operation):
            return self.cursor(factory=_TimedCursor).execute(sql, parameters)


# Concurrent requests wait this long for a write lock instead of failing with
# "database is locked".
SQLITE_BUSY_TIMEOUT_SECONDS = 15


def enable_write_ahead_log() -> None:
    """Production: readers no longer block the writer (the mode persists in the file)."""
    conn = get_connection()
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        conn.execute("PRAGMA synchronous=NORMAL")
        logger.info("sqlite_journal_mode mode=%s", mode)
    finally:
        conn.close()


def get_connection():
    validate_database_path(DB_PATH)
    conn = sqlite3.connect(DB_PATH, factory=_TimedConnection, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _upgrade_card_pending_actions(conn):
    conn.execute("SAVEPOINT card_pending_upgrade")
    try:
        _upgrade_card_pending_actions_schema(conn)
    except Exception:
        conn.execute("ROLLBACK TO card_pending_upgrade")
        conn.execute("RELEASE card_pending_upgrade")
        raise
    conn.execute("RELEASE card_pending_upgrade")


def _upgrade_card_pending_actions_schema(conn):
    """Preserve all pending rows while extending the existing confirmation store.

    SQLite cannot alter a CHECK or NOT NULL constraint. Copy and rename within
    the initializer's transaction; no customer/card records are rebuilt.
    """
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'pending_actions'").fetchone()[0]
    if "'report_card_incident'" not in sql or "'pay_loan_emi'" not in sql or "'freeze_account'" not in sql:
        previous_columns = {row['name'] for row in conn.execute("PRAGMA table_info(pending_actions)")}
        conn.execute("""CREATE TABLE pending_actions_card_upgrade (
            confirmation_id TEXT PRIMARY KEY, customer_key TEXT NOT NULL,
            session_id TEXT, conversation_id TEXT, original_turn_id TEXT,
            action_type TEXT NOT NULL CHECK (action_type IN
                ('create_support_ticket','freeze_card','unfreeze_card','block_card','report_card_incident',
                 'submit_card_replacement','cancel_card_replacement','approve_card_replacement',
                 'dispatch_card_replacement','deliver_card_replacement','reject_card_replacement',
                 'pay_loan_emi','freeze_account','unfreeze_account')),
            action_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','executed','declined','expired')),
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL, consumed_at TEXT,
            result_ticket_ref TEXT, action_context TEXT,
            CHECK (status != 'pending' OR (session_id IS NOT NULL AND session_id != '' AND
                ((action_type = 'create_support_ticket' AND conversation_id IS NOT NULL AND original_turn_id IS NOT NULL)
                 OR (action_type != 'create_support_ticket' AND action_context IS NOT NULL)))),
            FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id),
            FOREIGN KEY (original_turn_id) REFERENCES conversation_turns(turn_id)
        )""")
        context_column = "action_context" if "action_context" in previous_columns else "NULL"
        conn.execute(f"""INSERT INTO pending_actions_card_upgrade
            (confirmation_id,customer_key,session_id,conversation_id,original_turn_id,
             action_type,action_json,status,created_at,expires_at,consumed_at,result_ticket_ref,action_context)
            SELECT confirmation_id,customer_key,session_id,conversation_id,original_turn_id,
             action_type,action_json,status,created_at,expires_at,consumed_at,result_ticket_ref,{context_column}
            FROM pending_actions""")
        conn.execute("DROP TABLE pending_actions")
        conn.execute("ALTER TABLE pending_actions_card_upgrade RENAME TO pending_actions")
    card_columns = {row['name'] for row in conn.execute("PRAGMA table_info(cards)")}
    if "state_version" not in card_columns:
        conn.execute("ALTER TABLE cards ADD COLUMN state_version INTEGER NOT NULL DEFAULT 0")
    _create_card_workflow_tables(conn)


def _create_card_workflow_tables(conn):
    # As with conversations, stable owner keys use service joins rather than an
    # FK to the legacy partial customer-key index. Entity references do use FKs.
    statements = (
        """CREATE TABLE IF NOT EXISTS card_incidents (
            incident_ref TEXT PRIMARY KEY, customer_key TEXT NOT NULL,
            card_ref TEXT NOT NULL REFERENCES card_public_refs(card_ref),
            category TEXT NOT NULL CHECK(category IN ('LOST','STOLEN','DAMAGED','EXPIRED')),
            status TEXT NOT NULL DEFAULT 'REPORTED' CHECK(status = 'REPORTED'),
            created_at TEXT NOT NULL, confirmation_id TEXT NOT NULL REFERENCES pending_actions(confirmation_id),
            block_operation_ref TEXT, UNIQUE(card_ref,category))""",
        """CREATE INDEX IF NOT EXISTS idx_card_incidents_owner ON card_incidents(customer_key,created_at)""",
        """CREATE TABLE IF NOT EXISTS card_replacement_requests (
            replacement_ref TEXT PRIMARY KEY, customer_key TEXT NOT NULL,
            card_ref TEXT NOT NULL REFERENCES card_public_refs(card_ref),
            incident_ref TEXT REFERENCES card_incidents(incident_ref), reason TEXT NOT NULL
                CHECK(reason IN ('LOST','STOLEN','DAMAGED','EXPIRED')),
            status TEXT NOT NULL CHECK(status IN ('DRAFT','PENDING_CONFIRMATION','REQUESTED','APPROVED',
                'DISPATCHED','DELIVERED','REJECTED','CANCELLED')),
            delivery_address_json TEXT, address_source TEXT NOT NULL,
            address_confirmed_at TEXT, version INTEGER NOT NULL DEFAULT 0,
            idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(customer_key,idempotency_key))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_card_replacement ON card_replacement_requests(card_ref)
            WHERE status IN ('DRAFT','PENDING_CONFIRMATION','REQUESTED','APPROVED','DISPATCHED')""",
        """CREATE INDEX IF NOT EXISTS idx_card_replacement_owner ON card_replacement_requests(customer_key,status,created_at)""",
        """CREATE TABLE IF NOT EXISTS card_replacement_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            replacement_ref TEXT NOT NULL REFERENCES card_replacement_requests(replacement_ref),
            customer_key TEXT NOT NULL, event_type TEXT NOT NULL,
            previous_state TEXT, new_state TEXT NOT NULL, actor TEXT NOT NULL,
            outcome TEXT NOT NULL, occurred_at TEXT NOT NULL, confirmation_id TEXT)""",
        """CREATE INDEX IF NOT EXISTS idx_card_replacement_events ON card_replacement_events(customer_key,replacement_ref,event_id)""",
        """CREATE TABLE IF NOT EXISTS card_workflow_contexts (
            customer_key TEXT NOT NULL, session_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
            context_json TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(customer_key,session_id,conversation_id))""",
    )
    for statement in statements:
        conn.execute(statement)


def initialize_database():
    conn = get_connection()
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS customers (
            customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_key TEXT,
            name TEXT NOT NULL,
            email TEXT UNIQUE,
            phone TEXT,
            monthly_income REAL DEFAULT 0,
            password_hash TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS accounts (
        account_id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL,
        account_number TEXT UNIQUE NOT NULL,
        account_type TEXT NOT NULL,
        balance REAL DEFAULT 0,
        status TEXT DEFAULT 'ACTIVE',
        FOREIGN KEY (customer_id)
            REFERENCES customers(customer_id)
    );

        CREATE TABLE IF NOT EXISTS transactions (
        transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL,
        transaction_type TEXT NOT NULL,
        amount REAL NOT NULL,
        merchant TEXT,
        category TEXT,
        status TEXT DEFAULT 'SUCCESS',
        reference_id TEXT UNIQUE,
        transaction_date DATETIME DEFAULT CURRENT_TIMESTAMP,
        description TEXT,
        FOREIGN KEY (account_id)
            REFERENCES accounts(account_id)
    );

        CREATE TABLE IF NOT EXISTS transaction_payment_metadata (
        transaction_id INTEGER PRIMARY KEY,
        payment_method TEXT NOT NULL DEFAULT 'UNKNOWN',
        is_synthetic INTEGER NOT NULL DEFAULT 0,
        synthetic_scenario TEXT,
        synthetic_network_ref TEXT,
        synthetic_beneficiary TEXT,
        metadata_source TEXT NOT NULL DEFAULT 'UNVERIFIED',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (transaction_id)
            REFERENCES transactions(transaction_id)
    );

        CREATE TABLE IF NOT EXISTS cards (
        card_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL,
        card_type TEXT NOT NULL,
        last_four TEXT NOT NULL,
        status TEXT DEFAULT 'ACTIVE',
        expiry_date TEXT,
        FOREIGN KEY (account_id)
            REFERENCES accounts(account_id)
    );

        CREATE TABLE IF NOT EXISTS loans (
        loan_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL,
        loan_type TEXT NOT NULL,
        principal_amount REAL NOT NULL,
        interest_rate REAL NOT NULL,
        tenure_months INTEGER NOT NULL,
        outstanding_amount REAL,
        status TEXT DEFAULT 'ACTIVE',
        monthly_emi REAL,
        remaining_tenure_months INTEGER,
        next_emi_date TEXT,
        completion_date TEXT,
        FOREIGN KEY (account_id)
            REFERENCES accounts(account_id)
    );

        CREATE TABLE IF NOT EXISTS support_cases (
        case_id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL,
        issue_type TEXT NOT NULL,
        description TEXT,
        status TEXT DEFAULT 'OPEN',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (customer_id)
            REFERENCES customers(customer_id)
    );

        CREATE TABLE IF NOT EXISTS reminders (
        reminder_id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        due_date TEXT,
        status TEXT DEFAULT 'PENDING',
        FOREIGN KEY (customer_id)
            REFERENCES customers(customer_id)
    );

        CREATE TABLE IF NOT EXISTS audit_logs (
        log_id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER,
        action TEXT NOT NULL,
        details TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (customer_id)
            REFERENCES customers(customer_id)
    );

        CREATE TABLE IF NOT EXISTS signin_audit_logs (
        log_id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER,
        email_attempted TEXT NOT NULL,
        timestamp_utc TEXT NOT NULL,
        timestamp_ist TEXT NOT NULL,
        login_result TEXT NOT NULL,
        ip_address TEXT,
        user_agent TEXT,
        device_platform TEXT,
        FOREIGN KEY (customer_id)
            REFERENCES customers(customer_id)
    );

        CREATE TABLE IF NOT EXISTS conversations (
            conversation_id TEXT PRIMARY KEY,
            customer_key TEXT NOT NULL,
            title TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'archived', 'closed')),
            context_summary_json TEXT,
            context_summary_through_sequence INTEGER NOT NULL DEFAULT 0
                CHECK (context_summary_through_sequence >= 0)
            -- Ownership is enforced by the service against the authenticated
            -- stable key. Avoid a parent FK because legacy DB migration adds
            -- the customer_key uniqueness index after this schema script.
        );

        CREATE TABLE IF NOT EXISTS conversation_turns (
            turn_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            sequence_number INTEGER NOT NULL CHECK (sequence_number > 0),
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            input_type TEXT CHECK (input_type IN ('text', 'audio')),
            user_text_or_transcript TEXT,
            input_language TEXT,
            detected_languages_json TEXT,
            is_code_mixed INTEGER NOT NULL DEFAULT 0 CHECK (is_code_mixed IN (0, 1)),
            assistant_response_text TEXT,
            response_language TEXT,
            requested_output_mode TEXT
                CHECK (requested_output_mode IN ('text', 'speech', 'both')),
            client_turn_id TEXT,
            processing_status TEXT NOT NULL DEFAULT 'completed'
                CHECK (processing_status IN ('pending', 'processing', 'completed', 'failed')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (conversation_id, sequence_number),
            FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_conversations_owner_updated
            ON conversations(customer_key, updated_at DESC, conversation_id DESC);
        CREATE INDEX IF NOT EXISTS idx_conversation_turns_order
            ON conversation_turns(conversation_id, sequence_number);

        -- Scam assessments intentionally store only redacted evidence and
        -- structured findings. Original message text/audio is never persisted.
        CREATE TABLE IF NOT EXISTS scam_assessments (
            assessment_id TEXT PRIMARY KEY,
            customer_key TEXT NOT NULL,
            source_type TEXT NOT NULL CHECK (source_type = 'typed_message'),
            source_mode TEXT NOT NULL DEFAULT 'typed_message'
                CHECK (source_mode IN ('typed_message', 'voice_call')),
            risk_level TEXT NOT NULL CHECK (risk_level IN ('UNKNOWN', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
            indicators_json TEXT NOT NULL,
            explanation TEXT NOT NULL,
            evidence_strength TEXT NOT NULL CHECK (evidence_strength IN ('NONE', 'LIMITED', 'MODERATE', 'STRONG')),
            warning TEXT NOT NULL,
            recommended_steps_json TEXT NOT NULL,
            detected_languages_json TEXT NOT NULL,
            is_code_mixed INTEGER NOT NULL CHECK (is_code_mixed IN (0, 1)),
            language_status TEXT NOT NULL CHECK (language_status IN ('supported', 'uncertain', 'unsupported')),
            engine_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            redacted_transcript TEXT,
            transcript_expires_at TEXT,
            transcript_status TEXT NOT NULL DEFAULT 'NOT_STORED'
                CHECK (transcript_status IN ('NOT_STORED', 'AVAILABLE', 'EXPIRED'))
        );
        CREATE INDEX IF NOT EXISTS idx_scam_assessments_owner_created
            ON scam_assessments(customer_key, created_at DESC, assessment_id DESC);

        -- Transaction-risk public references are independent random handles;
        -- existing transaction.reference_id values remain untouched.
        CREATE TABLE IF NOT EXISTS transaction_public_refs (
            transaction_ref TEXT PRIMARY KEY,
            transaction_id INTEGER NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id)
                ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_transaction_public_refs_transaction
            ON transaction_public_refs(transaction_id);

        -- Store only the structured engine result and ownership/freshness
        -- metadata. Transaction facts remain in the transactions table.
        CREATE TABLE IF NOT EXISTS transaction_risk_assessments (
            assessment_id TEXT PRIMARY KEY,
            customer_key TEXT NOT NULL,
            transaction_id INTEGER NOT NULL,
            assessment_json TEXT NOT NULL,
            engine_version TEXT NOT NULL,
            history_fingerprint TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (customer_key, transaction_id, history_fingerprint),
            FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id)
                ON DELETE RESTRICT
        );
        CREATE INDEX IF NOT EXISTS idx_transaction_risk_assessments_owner_created
            ON transaction_risk_assessments(customer_key, created_at DESC, assessment_id DESC);
        CREATE INDEX IF NOT EXISTS idx_transaction_risk_assessments_transaction
            ON transaction_risk_assessments(transaction_id, created_at DESC);
        """)

        # Serialize schema inspection and migration so two app processes can
        # safely start against the same older database at the same time.
        conn.execute("BEGIN IMMEDIATE")

        # Assistant retry idempotency is additive. Existing persisted turns are
        # preserved; only new requests populate client_turn_id.
        turn_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(conversation_turns)")
        }
        if "client_turn_id" not in turn_columns:
            conn.execute("ALTER TABLE conversation_turns ADD COLUMN client_turn_id TEXT")
        if "detected_languages_json" not in turn_columns:
            conn.execute("ALTER TABLE conversation_turns ADD COLUMN detected_languages_json TEXT")
        if "is_code_mixed" not in turn_columns:
            conn.execute(
                "ALTER TABLE conversation_turns ADD COLUMN is_code_mixed INTEGER NOT NULL DEFAULT 0"
            )
        if "deleted_at" not in turn_columns:
            conn.execute("ALTER TABLE conversation_turns ADD COLUMN deleted_at TEXT")
        conversation_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(conversations)")
        }
        if "context_summary_json" not in conversation_columns:
            conn.execute("ALTER TABLE conversations ADD COLUMN context_summary_json TEXT")
        if "context_summary_through_sequence" not in conversation_columns:
            conn.execute(
                "ALTER TABLE conversations ADD COLUMN context_summary_through_sequence "
                "INTEGER NOT NULL DEFAULT 0 CHECK (context_summary_through_sequence >= 0)"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversation_turns_visible "
            "ON conversation_turns(conversation_id, deleted_at, sequence_number)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_conversation_turns_client_id "
            "ON conversation_turns(conversation_id, client_turn_id) "
            "WHERE role = 'user' AND client_turn_id IS NOT NULL"
        )

        # Customer Support Phase 2: add the ticket contract without rebuilding
        # support_cases or changing its internal integer primary keys. Legacy
        # issue_type values remain untouched; unrecognized values map to the
        # new public category "other" while the original stays available in
        # issue_type for preservation.
        support_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(support_cases)")
        }
        required_legacy_columns = {
            "case_id", "customer_id", "issue_type", "description", "status", "created_at"
        }
        if not required_legacy_columns.issubset(support_columns):
            raise RuntimeError("The existing support_cases schema is not recognized.")

        support_additions = (
            ("ticket_ref", "TEXT"),
            ("category", "TEXT NOT NULL DEFAULT 'other' CHECK (category IN ('account','card','transaction','digital_banking','loan','deposit','other'))"),
            ("subject", "TEXT NOT NULL DEFAULT 'Existing support case'"),
            ("priority", "TEXT NOT NULL DEFAULT 'MEDIUM' CHECK (priority IN ('LOW','MEDIUM','HIGH','URGENT'))"),
            ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ("origin", "TEXT NOT NULL DEFAULT 'legacy_import' CHECK (origin IN ('customer_form','assistant_confirmed','legacy_import'))"),
            ("is_synthetic_demo", "INTEGER NOT NULL DEFAULT 1 CHECK (is_synthetic_demo IN (0,1))"),
            ("conversation_id", "TEXT"),
            ("language", "TEXT CHECK (language IS NULL OR language IN ('kn-IN','en-IN','hi-IN'))"),
        )
        for column_name, column_definition in support_additions:
            if column_name not in support_columns:
                conn.execute(
                    f"ALTER TABLE support_cases ADD COLUMN {column_name} {column_definition}"
                )

        # Known legacy status spellings can be normalized safely. Unknown
        # states stop the migration transaction instead of being guessed.
        status_map = {
            "open": "OPEN",
            "in_progress": "IN_PROGRESS",
            "in progress": "IN_PROGRESS",
            "waiting_for_customer": "WAITING_FOR_CUSTOMER",
            "waiting for customer": "WAITING_FOR_CUSTOMER",
            "resolved": "RESOLVED",
            "closed": "CLOSED",
        }
        existing_cases = conn.execute(
            "SELECT case_id, issue_type, status, created_at, ticket_ref, category, updated_at "
            "FROM support_cases ORDER BY case_id"
        ).fetchall()
        for existing_case in existing_cases:
            raw_status = existing_case["status"]
            normalized_status = status_map.get(str(raw_status or "").strip().casefold())
            if normalized_status is None:
                raise RuntimeError("An unrecognized legacy support status prevents migration.")
            raw_issue_type = str(existing_case["issue_type"] or "").strip().casefold()
            category_aliases = {
                "account": "account", "card": "card", "transaction": "transaction",
                "digital_banking": "digital_banking", "digital banking": "digital_banking",
                "loan": "loan", "deposit": "deposit", "other": "other",
            }
            category = category_aliases.get(raw_issue_type, "other")
            ticket_ref = existing_case["ticket_ref"]
            # Repair only missing or colliding references, making interrupted
            # or partially applied migrations safe to rerun.
            if not ticket_ref or conn.execute(
                "SELECT 1 FROM support_cases WHERE ticket_ref = ? AND case_id <> ? LIMIT 1",
                (ticket_ref, existing_case["case_id"]),
            ).fetchone():
                while True:
                    ticket_ref = "VS-" + secrets.token_hex(16).upper()
                    if not conn.execute(
                        "SELECT 1 FROM support_cases WHERE ticket_ref = ? LIMIT 1",
                        (ticket_ref,),
                    ).fetchone():
                        break
            conn.execute(
                "UPDATE support_cases SET ticket_ref = ?, category = ?, "
                "status = ?, updated_at = COALESCE(NULLIF(updated_at, ''), created_at) "
                "WHERE case_id = ?",
                (ticket_ref, category, normalized_status, existing_case["case_id"]),
            )

        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_support_cases_ticket_ref "
            "ON support_cases(ticket_ref)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_support_cases_owner_created "
            "ON support_cases(customer_id, created_at DESC, case_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_support_cases_conversation "
            "ON support_cases(conversation_id)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS support_case_events (
                event_id TEXT PRIMARY KEY,
                case_id INTEGER NOT NULL,
                from_status TEXT,
                to_status TEXT NOT NULL,
                actor_type TEXT NOT NULL CHECK (actor_type IN ('system','customer')),
                occurred_at TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                -- Normal service operations append only. Cascade deletion is
                -- retained for the repository's explicit full demo-data reset.
                FOREIGN KEY (case_id) REFERENCES support_cases(case_id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_support_case_events_case_time "
            "ON support_case_events(case_id, occurred_at, event_id)"
        )
        # One stable initial event per legacy ticket; the deterministic ID
        # makes migration reruns idempotent without changing existing cases.
        for existing_case in existing_cases:
            event_id = "legacy-" + str(existing_case["case_id"])
            conn.execute(
                "INSERT OR IGNORE INTO support_case_events "
                "(event_id, case_id, from_status, to_status, actor_type, occurred_at, reason_code) "
                "VALUES (?, ?, NULL, ?, 'system', ?, 'legacy_import')",
                (event_id, existing_case["case_id"], status_map[str(existing_case["status"] or "").strip().casefold()], existing_case["created_at"] or ""),
            )

        # Short-lived, single-use assistant actions. The action payload is
        # validated JSON and is cleared when consumed or expired. Ownership is
        # bound to the authenticated stable key and an owner-checked conversation.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pending_actions (
                confirmation_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                session_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                original_turn_id TEXT NOT NULL,
                action_type TEXT NOT NULL CHECK (action_type = 'create_support_ticket'),
                action_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','executed','declined','expired')),
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT,
                result_ticket_ref TEXT,
                FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id),
                FOREIGN KEY (original_turn_id) REFERENCES conversation_turns(turn_id)
            )
        """)
        pending_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(pending_actions)")
        }
        if "session_id" not in pending_columns:
            conn.execute("ALTER TABLE pending_actions ADD COLUMN session_id TEXT")
            # Older pending rows cannot be proven to belong to the current
            # authenticated session; invalidate and scrub them conservatively.
            conn.execute(
                "UPDATE pending_actions SET status = 'expired', action_json = '{}', "
                "consumed_at = COALESCE(consumed_at, created_at) "
                "WHERE session_id IS NULL OR session_id = ''"
            )
        if "original_turn_id" not in pending_columns:
            conn.execute("ALTER TABLE pending_actions ADD COLUMN original_turn_id TEXT")
            # Existing proposals cannot be safely tied to the customer turn
            # that produced them, so invalidate and scrub them conservatively.
            conn.execute(
                "UPDATE pending_actions SET status = 'expired', action_json = '{}', "
                "consumed_at = COALESCE(consumed_at, created_at) "
                "WHERE original_turn_id IS NULL OR original_turn_id = ''"
            )
        _upgrade_card_pending_actions(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_actions_owner_session_expiry "
            "ON pending_actions(customer_key, session_id, status, expires_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_actions_conversation "
            "ON pending_actions(conversation_id, customer_key)"
        )

        # Phase 3 adds voice as an assessment source without rebuilding the
        # existing table or rewriting prior assessment rows.
        scam_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(scam_assessments)")
        }
        if "source_mode" not in scam_columns:
            conn.execute(
                "ALTER TABLE scam_assessments ADD COLUMN source_mode TEXT NOT NULL "
                "DEFAULT 'typed_message' CHECK (source_mode IN ('typed_message', 'voice_call'))"
            )
        # Additive call transcript retention. Historical rows remain NOT_STORED.
        if "redacted_transcript" not in scam_columns:
            conn.execute("ALTER TABLE scam_assessments ADD COLUMN redacted_transcript TEXT")
        if "transcript_expires_at" not in scam_columns:
            conn.execute("ALTER TABLE scam_assessments ADD COLUMN transcript_expires_at TEXT")
        if "transcript_status" not in scam_columns:
            conn.execute(
                "ALTER TABLE scam_assessments ADD COLUMN transcript_status TEXT NOT NULL "
                "DEFAULT 'NOT_STORED' CHECK (transcript_status IN ('NOT_STORED', 'AVAILABLE', 'EXPIRED'))"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scam_assessments_transcript_expiry "
            "ON scam_assessments(transcript_status, transcript_expires_at)"
        )

        # Additive migration for databases created before customer_key existed.
        customer_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(customers)")
        }
        if "customer_key" not in customer_columns:
            conn.execute("ALTER TABLE customers ADD COLUMN customer_key TEXT")
        if "password_hash" not in customer_columns:
            conn.execute("ALTER TABLE customers ADD COLUMN password_hash TEXT")
        for col_name in (
            "address_line_1",
            "address_line_2",
            "city",
            "state",
            "postal_code",
            "country",
            "profile_updated_at",
        ):
            if col_name not in customer_columns:
                conn.execute(f"ALTER TABLE customers ADD COLUMN {col_name} TEXT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS profile_change_audit_logs (
                audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                customer_key TEXT NOT NULL,
                action TEXT NOT NULL,
                changed_fields TEXT NOT NULL,
                verification_method TEXT NOT NULL,
                session_id TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_clarifications (
                clarification_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                pending_kind TEXT NOT NULL,
                account_type TEXT,
                candidate_refs_json TEXT NOT NULL,
                original_params_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_account_clarifications_scope
            ON account_clarifications(customer_key, conversation_id, status)
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS statement_download_tokens (
                token TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                account_ref TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                output_format TEXT NOT NULL,
                filename TEXT NOT NULL,
                media_type TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT
            )
        """)

        account_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(accounts)").fetchall()
        }
        if "state_version" not in account_columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN state_version INTEGER NOT NULL DEFAULT 0")
        if "status_updated_at" not in account_columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN status_updated_at TEXT")
        if "status_reason" not in account_columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN status_reason TEXT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_security_audit_logs (
                audit_id TEXT PRIMARY KEY,
                customer_id INTEGER NOT NULL,
                customer_key TEXT NOT NULL,
                account_ref TEXT NOT NULL,
                operation TEXT NOT NULL CHECK (operation IN ('FREEZE','UNFREEZE','CLOSE_BLOCKED')),
                previous_status TEXT,
                new_status TEXT,
                reason TEXT,
                actor_type TEXT NOT NULL DEFAULT 'customer',
                verification_method TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK (outcome IN ('succeeded','failed','declined','expired')),
                error_code TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_account_security_audit_owner
            ON account_security_audit_logs(customer_key, created_at DESC, audit_id DESC)
        """)

        for email, customer_key in DEMO_CUSTOMER_KEYS.items():
            conn.execute(
                """
                UPDATE customers
                SET customer_key = ?
                WHERE LOWER(email) = LOWER(?)
                  AND (customer_key IS NULL OR TRIM(customer_key) = '')
                """,
                (customer_key, email),
            )

        # Give any non-demo legacy customers a persistent opaque key too.
        legacy_customers = conn.execute(
            """
            SELECT customer_id
            FROM customers
            WHERE customer_key IS NULL OR TRIM(customer_key) = ''
            """
        ).fetchall()
        for customer in legacy_customers:
            conn.execute(
                "UPDATE customers SET customer_key = ? WHERE customer_id = ?",
                (f"customer-{uuid.uuid4().hex}", customer["customer_id"]),
            )

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
                idx_customers_customer_key
            ON customers(customer_key)
            """
        )

        # Repair missing, empty, or malformed demo customer password hashes idempotently
        # when explicit environment credentials are configured; preserve valid hashes.
        for customer_key in DEMO_CUSTOMER_PASSWORD_ENV:
            demo_row = conn.execute(
                """
                SELECT customer_id, password_hash
                FROM customers
                WHERE customer_key = ?
                """,
                (customer_key,),
            ).fetchone()
            if demo_row is None:
                continue
            existing_hash = demo_row["password_hash"]
            if is_valid_password_hash(existing_hash):
                continue
            new_hash = get_configured_demo_password_hash(customer_key)
            if new_hash is not None:
                conn.execute(
                    "UPDATE customers SET password_hash = ? WHERE customer_id = ?",
                    (new_hash, demo_row["customer_id"]),
                )
                logger.info(
                    "demo_password_hash_initialized customer_key=%s previous_state=%s",
                    customer_key,
                    "malformed" if existing_hash else "missing",
                )
            elif existing_hash is not None:
                conn.execute(
                    "UPDATE customers SET password_hash = NULL WHERE customer_id = ?",
                    (demo_row["customer_id"],),
                )

        # Scam Investigation: additive owner-scoped tracking and evidence links.
        # Existing assessment rows are referenced by public UUIDs and are never
        # copied into these tables. Internal integer keys stay service-only.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigations (
                investigation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                investigation_ref TEXT NOT NULL UNIQUE,
                customer_key TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN (
                    'MESSAGE_SCAM','CALL_SCAM','TRANSACTION_RISK',
                    'ACCOUNT_SECURITY','OTHER'
                )),
                status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN (
                    'OPEN','UNDER_REVIEW','WAITING_FOR_INFORMATION','RESOLVED','CLOSED'
                )),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_at TEXT,
                closed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigation_evidence (
                evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                investigation_id INTEGER NOT NULL,
                evidence_type TEXT NOT NULL CHECK (evidence_type IN (
                    'MESSAGE_ASSESSMENT','CALL_ASSESSMENT','TRANSACTION_RISK_ASSESSMENT'
                )),
                assessment_id TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                UNIQUE (investigation_id, evidence_type, assessment_id),
                FOREIGN KEY (investigation_id) REFERENCES investigations(investigation_id)
                    ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigation_events (
                event_id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                customer_key TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (event_type IN (
                    'CREATED','EVIDENCE_LINKED','INFORMATION_ADDED',
                    'STATUS_CHANGED','CLOSED'
                )),
                summary TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                occurred_at TEXT NOT NULL,
                FOREIGN KEY (investigation_id) REFERENCES investigations(investigation_id)
                    ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigation_pending_actions (
                confirmation_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                session_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                original_turn_id TEXT NOT NULL,
                action_type TEXT NOT NULL CHECK (action_type IN (
                    'create_investigation','link_investigation_evidence',
                    'add_investigation_note','change_investigation_status',
                    'close_investigation'
                )),
                action_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                    'pending','executed','declined','expired'
                )),
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT,
                result_investigation_ref TEXT,
                FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id),
                FOREIGN KEY (original_turn_id) REFERENCES conversation_turns(turn_id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigations_owner_updated "
            "ON investigations(customer_key, updated_at DESC, investigation_id DESC)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_investigations_public_ref "
            "ON investigations(investigation_ref)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigation_evidence_parent "
            "ON investigation_evidence(investigation_id, linked_at, evidence_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigation_events_parent "
            "ON investigation_events(investigation_id, occurred_at, event_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigation_events_owner "
            "ON investigation_events(customer_key, occurred_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigation_pending_owner_expiry "
            "ON investigation_pending_actions(customer_key, session_id, status, expires_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_investigation_pending_conversation "
            "ON investigation_pending_actions(conversation_id, customer_key)"
        )
        # Synthetic account-opening applications. Additive only: no existing
        # table is altered and no existing row is read or rewritten.
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS account_applications (
                application_id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_ref TEXT NOT NULL UNIQUE,
                customer_key TEXT NOT NULL,
                account_type TEXT CHECK (
                    account_type IS NULL
                    OR account_type IN ('SAVINGS', 'SALARY', 'CURRENT')
                ),
                status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (
                    status IN ('DRAFT', 'PENDING_CONFIRMATION', 'SUBMITTED')
                ),
                full_name TEXT NOT NULL,
                date_of_birth TEXT,
                phone TEXT,
                email TEXT,
                address_line TEXT,
                city TEXT,
                state TEXT,
                postal_code TEXT,
                employment_category TEXT,
                nominee_name TEXT,
                nominee_relationship TEXT,
                review_digest TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                review_prepared_at TEXT,
                submitted_at TEXT
            );

            CREATE TABLE IF NOT EXISTS account_application_documents (
                document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL,
                customer_key TEXT NOT NULL,
                document_type TEXT NOT NULL CHECK (
                    document_type IN ('AADHAAR_DEMO', 'PAN_DEMO', 'ADDRESS_PROOF_DEMO')
                ),
                storage_id TEXT NOT NULL UNIQUE,
                media_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                content_sha256 TEXT NOT NULL,
                uploaded_at TEXT NOT NULL,
                UNIQUE (application_id, document_type),
                FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
            );

            CREATE TABLE IF NOT EXISTS account_application_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL,
                customer_key TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
            );
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_account_applications_owner "
            "ON account_applications(customer_key, created_at DESC, application_id DESC)"
        )
        ensure_account_provisioning_schema(conn)
        ensure_account_onboarding_schema(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_account_application_documents_owner "
            "ON account_application_documents(customer_key, application_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_account_application_events_parent "
            "ON account_application_events(application_id, occurred_at, event_id)"
        )

        # Support Ticket Drafts: Persistent structured draft state across multi-turn voice/chat flows.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS support_ticket_drafts (
                draft_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                customer_key TEXT NOT NULL,
                category TEXT,
                priority TEXT,
                subject TEXT,
                description TEXT,
                amount REAL,
                debit_confirmed INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'collecting'
                    CHECK (status IN ('collecting', 'proposed', 'submitted', 'cancelled')),
                confirmation_id TEXT,
                result_ticket_ref TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(conversation_id, customer_key)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_support_ticket_drafts_owner "
            "ON support_ticket_drafts(customer_key, updated_at DESC)"
        )

        # Notification Center: Customer-isolated event alerts and reminders.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notifications (
                notification_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('loan_emi', 'banking_alert', 'support_update', 'security_alert')),
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                event_ref TEXT,
                is_read INTEGER DEFAULT 0 CHECK (is_read IN (0, 1)),
                created_at TEXT NOT NULL,
                metadata_json TEXT DEFAULT '{}'
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_event_unique "
            "ON notifications(customer_key, event_ref) WHERE event_ref IS NOT NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_owner_created "
            "ON notifications(customer_key, created_at DESC, notification_id DESC)"
        )

        # Uploaded Attachments: Customer-isolated document and photo uploads with extracted text.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS uploaded_attachments (
                attachment_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                conversation_id TEXT,
                file_name TEXT NOT NULL,
                file_type TEXT NOT NULL,
                file_size_bytes INTEGER NOT NULL,
                extracted_text TEXT NOT NULL,
                summary_metadata_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_uploaded_attachments_owner "
            "ON uploaded_attachments(customer_key, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_uploaded_attachments_conversation "
            "ON uploaded_attachments(conversation_id, customer_key)"
        )

        # Android SMS Threat Intelligence (Phase 2): Additive customer-scoped
        # paired companion devices and redacted SMS threat events.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS paired_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL UNIQUE,
                customer_key TEXT NOT NULL,
                device_name TEXT NOT NULL,
                device_model TEXT,
                android_version TEXT,
                app_version TEXT,
                status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACTIVE', 'PAUSED', 'REVOKED')),
                pairing_code_hash TEXT UNIQUE,
                pairing_code_expires_at TEXT,
                token_hash TEXT UNIQUE,
                created_at TEXT NOT NULL,
                paired_at TEXT,
                last_seen_at TEXT,
                revoked_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (customer_key) REFERENCES customers(customer_key) ON DELETE RESTRICT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paired_devices_customer_status "
            "ON paired_devices(customer_key, status, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paired_devices_pairing_lookup "
            "ON paired_devices(pairing_code_hash, status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_paired_devices_token_lookup "
            "ON paired_devices(token_hash, status)"
        )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS sms_threat_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sms_event_id TEXT NOT NULL UNIQUE,
                customer_key TEXT NOT NULL,
                device_id TEXT NOT NULL,
                dedup_fingerprint TEXT NOT NULL,
                source_package TEXT NOT NULL,
                sender TEXT NOT NULL,
                sender_type TEXT NOT NULL CHECK (
                    sender_type IN (
                        'dlt_header', 'phone_number', 'phone', 'alphanumeric',
                        'short_code', 'shortcode', 'contact', 'unknown'
                    )
                ),
                redacted_message TEXT NOT NULL,
                message_timestamp TEXT NOT NULL,
                received_at TEXT NOT NULL,
                risk_level TEXT NOT NULL CHECK (
                    risk_level IN ('UNKNOWN', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')
                ),
                evidence_strength TEXT NOT NULL CHECK (
                    evidence_strength IN ('NONE', 'LIMITED', 'MODERATE', 'STRONG')
                ),
                indicators_json TEXT NOT NULL,
                explanation TEXT NOT NULL,
                warning TEXT NOT NULL,
                recommendations_json TEXT NOT NULL,
                detected_languages_json TEXT NOT NULL,
                code_mixed INTEGER NOT NULL DEFAULT 0 CHECK (code_mixed IN (0, 1)),
                language_status TEXT NOT NULL CHECK (
                    language_status IN ('supported', 'uncertain', 'unsupported')
                ),
                engine_version TEXT NOT NULL,
                alert_generated INTEGER NOT NULL DEFAULT 0 CHECK (alert_generated IN (0, 1)),
                acknowledged INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1)),
                acknowledged_at TEXT,
                UNIQUE (customer_key, dedup_fingerprint),
                FOREIGN KEY (customer_key) REFERENCES customers(customer_key) ON DELETE RESTRICT,
                FOREIGN KEY (device_id) REFERENCES paired_devices(device_id) ON DELETE RESTRICT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sms_threat_events_customer_received "
            "ON sms_threat_events(customer_key, received_at DESC, id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sms_threat_events_customer_device "
            "ON sms_threat_events(customer_key, device_id, received_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sms_threat_events_customer_risk "
            "ON sms_threat_events(customer_key, risk_level, acknowledged, received_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sms_threat_events_customer_timestamp "
            "ON sms_threat_events(customer_key, message_timestamp DESC)"
        )

        # Opaque public references for cards so API callers never expose raw numeric card_id.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS card_public_refs (
                card_ref TEXT PRIMARY KEY,
                card_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                FOREIGN KEY (card_id) REFERENCES cards(card_id) ON DELETE CASCADE
            )
        """)
        missing_card_refs = conn.execute("""
            SELECT c.card_id
            FROM cards c
            LEFT JOIN card_public_refs r ON c.card_id = r.card_id
            WHERE r.card_ref IS NULL
        """).fetchall()
        for row in missing_card_refs:
            conn.execute(
                """
                INSERT INTO card_public_refs (card_ref, card_id, created_at)
                VALUES (?, ?, datetime('now'))
                """,
                (f"VSC-{secrets.token_hex(12).upper()}", row["card_id"]),
            )

        # Opaque public references for loans so API callers and the LLM never expose raw numeric loan_id.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loans_account_id ON loans(account_id)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS loan_public_refs (
                loan_ref TEXT PRIMARY KEY,
                loan_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                FOREIGN KEY (loan_id) REFERENCES loans(loan_id) ON DELETE CASCADE
            )
        """)
        missing_loan_refs = conn.execute("""
            SELECT l.loan_id
            FROM loans l
            LEFT JOIN loan_public_refs r ON l.loan_id = r.loan_id
            WHERE r.loan_ref IS NULL
        """).fetchall()
        for row in missing_loan_refs:
            conn.execute(
                """
                INSERT INTO loan_public_refs (loan_ref, loan_id, created_at)
                VALUES (?, ?, datetime('now'))
                """,
                (f"VSL-{secrets.token_hex(12).upper()}", row["loan_id"]),
            )

        # Persistent loan repayment schedules (versioned, reproducible, Decimal-backed).
        conn.execute("""
            CREATE TABLE IF NOT EXISTS loan_repayment_schedules (
                schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,
                schedule_ref TEXT NOT NULL UNIQUE,
                loan_id INTEGER NOT NULL,
                schedule_version INTEGER NOT NULL CHECK (schedule_version > 0),
                principal_amount TEXT NOT NULL CHECK (CAST(principal_amount AS REAL) > 0),
                interest_rate TEXT NOT NULL CHECK (CAST(interest_rate AS REAL) >= 0),
                monthly_emi TEXT NOT NULL CHECK (CAST(monthly_emi AS REAL) >= 0),
                remaining_tenure_months INTEGER NOT NULL CHECK (remaining_tenure_months > 0),
                first_due_date TEXT NOT NULL,
                frequency TEXT NOT NULL DEFAULT 'MONTHLY' CHECK (frequency IN ('MONTHLY')),
                schedule_status TEXT NOT NULL DEFAULT 'ACTIVE'
                    CHECK (schedule_status IN ('ACTIVE', 'SUPERSEDED', 'COMPLETED')),
                calculation_version TEXT NOT NULL,
                rounding_mode TEXT NOT NULL,
                inputs_fingerprint TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                FOREIGN KEY (loan_id) REFERENCES loans(loan_id) ON DELETE CASCADE,
                UNIQUE (loan_id, schedule_version)
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_loan_schedules_one_active "
            "ON loan_repayment_schedules(loan_id) WHERE schedule_status = 'ACTIVE'"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loan_schedules_loan_version "
            "ON loan_repayment_schedules(loan_id, schedule_version DESC)"
        )

        # Persistent installment ledger rows linked to a schedule version and loan.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS loan_repayments (
                repayment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                repayment_ref TEXT NOT NULL UNIQUE,
                schedule_id INTEGER NOT NULL,
                loan_id INTEGER NOT NULL,
                installment_number INTEGER NOT NULL CHECK (installment_number > 0),
                due_date TEXT NOT NULL,
                opening_principal TEXT NOT NULL CHECK (CAST(opening_principal AS REAL) >= 0),
                emi_amount TEXT NOT NULL CHECK (CAST(emi_amount AS REAL) >= 0),
                interest_component TEXT NOT NULL CHECK (CAST(interest_component AS REAL) >= 0),
                principal_component TEXT NOT NULL CHECK (CAST(principal_component AS REAL) >= 0),
                closing_principal TEXT NOT NULL CHECK (CAST(closing_principal AS REAL) >= 0),
                status TEXT NOT NULL DEFAULT 'SCHEDULED'
                    CHECK (status IN ('SCHEDULED', 'PAID', 'OVERDUE')),
                paid_amount TEXT,
                paid_at TEXT,
                payment_transaction_ref TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (schedule_id) REFERENCES loan_repayment_schedules(schedule_id) ON DELETE CASCADE,
                FOREIGN KEY (loan_id) REFERENCES loans(loan_id) ON DELETE CASCADE,
                UNIQUE (schedule_id, installment_number)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loan_repayments_loan_due "
            "ON loan_repayments(loan_id, due_date, installment_number)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loan_repayments_schedule "
            "ON loan_repayments(schedule_id, installment_number)"
        )

        # Opaque public references for customer accounts.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_public_refs (
                account_ref TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
            )
        """)
        missing_account_refs = conn.execute("""
            SELECT a.account_id
            FROM accounts a
            LEFT JOIN account_public_refs r ON a.account_id = r.account_id
            WHERE r.account_ref IS NULL
        """).fetchall()
        for row in missing_account_refs:
            conn.execute(
                """
                INSERT INTO account_public_refs (account_ref, account_id, created_at)
                VALUES (?, ?, datetime('now'))
                """,
                (f"VSA-{secrets.token_hex(12).upper()}", row["account_id"]),
            )

        # Persistent, idempotent loan EMI payment records reconciling repayments, accounts, and transactions.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS loan_repayment_payments (
                payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                payment_ref TEXT NOT NULL UNIQUE,
                customer_id INTEGER NOT NULL,
                loan_id INTEGER NOT NULL,
                schedule_id INTEGER NOT NULL,
                repayment_id INTEGER NOT NULL UNIQUE,
                account_id INTEGER NOT NULL,
                transaction_id INTEGER NOT NULL UNIQUE,
                transaction_ref TEXT NOT NULL UNIQUE,
                confirmation_id TEXT NOT NULL UNIQUE,
                idempotency_key TEXT NOT NULL,
                request_fingerprint TEXT NOT NULL,
                amount TEXT NOT NULL CHECK (CAST(amount AS REAL) >= 0),
                status TEXT NOT NULL DEFAULT 'SUCCEEDED' CHECK (status IN ('SUCCEEDED')),
                created_at TEXT NOT NULL,
                FOREIGN KEY (customer_id) REFERENCES customers(customer_id) ON DELETE CASCADE,
                FOREIGN KEY (loan_id) REFERENCES loans(loan_id) ON DELETE CASCADE,
                FOREIGN KEY (schedule_id) REFERENCES loan_repayment_schedules(schedule_id) ON DELETE CASCADE,
                FOREIGN KEY (repayment_id) REFERENCES loan_repayments(repayment_id) ON DELETE CASCADE,
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE,
                FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id) ON DELETE CASCADE,
                FOREIGN KEY (confirmation_id) REFERENCES pending_actions(confirmation_id),
                UNIQUE (customer_id, idempotency_key)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loan_payments_loan_created "
            "ON loan_repayment_payments(loan_id, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_loan_payments_customer "
            "ON loan_repayment_payments(customer_id, created_at DESC)"
        )

        # Single-use, customer/session-scoped card action confirmations (e.g., permanent card block).
        conn.execute("""
            CREATE TABLE IF NOT EXISTS card_action_confirmations (
                confirmation_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                session_id TEXT NOT NULL,
                card_id INTEGER NOT NULL,
                action_type TEXT NOT NULL CHECK (action_type IN ('block_card')),
                reason TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'executed', 'declined', 'expired')),
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT,
                FOREIGN KEY (card_id) REFERENCES cards(card_id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_card_action_confirmations_owner "
            "ON card_action_confirmations(customer_key, status, expires_at)"
        )

        # Server-side session lifecycle & revocation tracking.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_sessions (
                session_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                auth_method TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS revoked_sessions (
                session_id TEXT PRIMARY KEY,
                customer_key TEXT NOT NULL,
                revoked_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_revoked_sessions_expires "
            "ON revoked_sessions(expires_at)"
        )

        # Phase 0 additive schema guards: server-side attachment expiry/deletion
        # and completed-turn replay metadata snapshot.
        att_cols = {row[1] for row in conn.execute("PRAGMA table_info(uploaded_attachments)").fetchall()}
        if "expires_at" not in att_cols:
            conn.execute("ALTER TABLE uploaded_attachments ADD COLUMN expires_at TEXT")
        if "deleted_at" not in att_cols:
            conn.execute("ALTER TABLE uploaded_attachments ADD COLUMN deleted_at TEXT")

        turn_cols = {row[1] for row in conn.execute("PRAGMA table_info(conversation_turns)").fetchall()}
        if "response_metadata_json" not in turn_cols:
            conn.execute("ALTER TABLE conversation_turns ADD COLUMN response_metadata_json TEXT")

        ensure_data_foundation_schema(conn)
        ensure_demo_active_card(conn)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print("VaaniShield database initialized successfully!")


def ensure_data_foundation_schema(conn):
    """Additive schema upgrades for ledger reconciliation, reversal linkage, and isolated fraud ground truth."""
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "accounts" in tables:
        acct_cols = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
        if "opening_balance" not in acct_cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN opening_balance REAL")

    if "transactions" in tables:
        tx_cols = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
        if "reversal_of_transaction_id" not in tx_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN reversal_of_transaction_id INTEGER "
                "REFERENCES transactions(transaction_id)"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_account_date "
            "ON transactions(account_id, transaction_date DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_status "
            "ON transactions(status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_reversal_of "
            "ON transactions(reversal_of_transaction_id) "
            "WHERE reversal_of_transaction_id IS NOT NULL"
        )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS synthetic_fraud_ground_truth (
            transaction_id INTEGER PRIMARY KEY,
            scenario_code TEXT NOT NULL,
            expected_risk_category TEXT NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (transaction_id)
                REFERENCES transactions(transaction_id) ON DELETE CASCADE
        )
    """)


def ensure_demo_active_card(conn):
    """Ensure the primary synthetic demo customer (`demo-arjun`) has one ACTIVE synthetic card.

    Idempotent controlled data-initialization safeguard:
    - Runs only if `demo-arjun` exists with an account and currently has ZERO `ACTIVE`
      cards (e.g., all existing demo cards were permanently blocked during testing).
    - Preserves all existing cards, incidents, replacement drafts, and audit logs.
    - Never creates duplicate cards and never stores PAN, CVV, or PIN credentials.
    - Leaves freshly seeded test databases (where `demo-arjun` already has active cards) untouched.
    """
    arjun = conn.execute(
        "SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'"
    ).fetchone()
    if not arjun:
        return None
    customer_id = int(arjun[0])
    primary_account = conn.execute(
        "SELECT account_id FROM accounts WHERE customer_id = ? ORDER BY CASE WHEN UPPER(account_type)='SAVINGS' THEN 0 ELSE 1 END, account_id ASC LIMIT 1",
        (customer_id,),
    ).fetchone()
    if not primary_account:
        return None
    account_id = int(primary_account[0])

    existing_demo = conn.execute(
        """
        SELECT c.card_id, r.card_ref
        FROM cards c
        JOIN accounts a ON a.account_id = c.account_id
        LEFT JOIN card_public_refs r ON r.card_id = c.card_id
        WHERE a.customer_id = ? AND c.last_four = '4321' AND c.expiry_date = '09/30'
        LIMIT 1
        """,
        (customer_id,),
    ).fetchone()
    if existing_demo:
        return None

    active_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM cards c
        JOIN accounts a ON a.account_id = c.account_id
        WHERE a.customer_id = ? AND UPPER(c.status) = 'ACTIVE'
        """,
        (customer_id,),
    ).fetchone()[0]
    if int(active_count or 0) > 0:
        return None

    cur = conn.execute(
        """
        INSERT INTO cards (account_id, card_type, last_four, status, expiry_date, state_version)
        VALUES (?, 'DEBIT', '4321', 'ACTIVE', '09/30', 0)
        """,
        (account_id,),
    )
    new_card_id = int(cur.lastrowid)
    new_card_ref = f"VSC-{secrets.token_hex(12).upper()}"
    conn.execute(
        "INSERT INTO card_public_refs (card_ref, card_id, created_at) VALUES (?, ?, datetime('now'))",
        (new_card_ref, new_card_id),
    )
    conn.execute(
        "INSERT INTO audit_logs (customer_id, action, details) VALUES (?, ?, ?)",
        (
            customer_id,
            "DEMO_SYNTHETIC_CARD_PROVISIONED",
            f"card_ref={new_card_ref}|card_type=DEBIT|last_four=4321|status=ACTIVE|expiry_date=09/30|synthetic_demo=true",
        ),
    )
    return {"card_id": new_card_id, "card_ref": new_card_ref, "card_type": "DEBIT", "last_four": "4321", "status": "ACTIVE", "expiry_date": "09/30"}


def ensure_account_provisioning_schema(conn):
    """Add provisioning metadata without rebuilding tables or rewriting old rows.

    Application submission retains its original CHECK constraint. Approval is
    recorded separately; provisioning status is derived from the linked account.
    Existing accounts have unknown opening dates and no source application.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    if "opened_at" not in columns:
        conn.execute("ALTER TABLE accounts ADD COLUMN opened_at TEXT")
    if "source_application_id" not in columns:
        conn.execute(
            "ALTER TABLE accounts ADD COLUMN source_application_id INTEGER "
            "REFERENCES account_applications(application_id)"
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_source_application "
        "ON accounts(source_application_id) WHERE source_application_id IS NOT NULL"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_application_approvals (
            application_id INTEGER PRIMARY KEY,
            approved_at TEXT NOT NULL,
            policy_version TEXT NOT NULL CHECK (policy_version = 'SYNTHETIC_V1'),
            FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
        )
    """)


EXPANDED_APPLICATION_DOCUMENT_TYPES = (
    "AADHAAR_DEMO",
    "PASSPORT_DEMO",
    "DRIVING_LICENCE_DEMO",
    "VOTER_ID_DEMO",
    "NREGA_JOB_CARD_DEMO",
    "NPR_LETTER_DEMO",
    "PAN_DEMO",
    "FORM60_DEMO",
    "ADDRESS_PROOF_DEMO",
    "PHOTOGRAPH_DEMO",
    "EMPLOYMENT_PROOF_DEMO",
    "BUSINESS_REG_DEMO",
)


def ensure_account_onboarding_schema(conn):
    """Add idempotent onboarding, timeline, cancellation, OTP, and policy columns."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "account_applications" not in tables:
        return
    app_columns = {row[1] for row in conn.execute("PRAGMA table_info(account_applications)")}
    if "customer_key" not in app_columns:
        # Legacy minimal test table without full onboarding columns.
        return

    additive_app_columns = (
        ("selected_ovd_type", "TEXT DEFAULT 'AADHAAR_DEMO'"),
        ("ovd_has_current_address", "INTEGER NOT NULL DEFAULT 1"),
        ("tax_declaration_type", "TEXT DEFAULT 'PAN'"),
        ("pan_reference", "TEXT"),
        ("form60_json", "TEXT"),
        ("supplementary_address_proof_type", "TEXT"),
        ("mobile_verified", "INTEGER NOT NULL DEFAULT 0"),
        ("mobile_verified_at", "TEXT"),
        ("mobile_verification_mode", "TEXT DEFAULT 'UNVERIFIED'"),
        ("photograph_required", "INTEGER"),
        ("employer_name", "TEXT"),
        ("employment_status", "TEXT"),
        ("employee_identifier", "TEXT"),
        ("declared_monthly_income", "TEXT"),
        ("business_name", "TEXT"),
        ("business_type", "TEXT"),
        ("business_address", "TEXT"),
        ("nature_of_business", "TEXT"),
        ("business_registration_type", "TEXT"),
        ("annual_turnover_band", "TEXT"),
        ("initial_deposit_amount", "TEXT DEFAULT '0.00'"),
        ("initial_deposit_status", "TEXT DEFAULT 'NOT_REQUIRED'"),
        ("consent_accepted", "INTEGER NOT NULL DEFAULT 0"),
        ("consent_accepted_at", "TEXT"),
        ("cancelled_at", "TEXT"),
        ("cancelled_from_status", "TEXT"),
        ("cancellation_reason", "TEXT"),
        ("archived_at", "TEXT"),
        ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
    )
    for col_name, col_def in additive_app_columns:
        if col_name not in app_columns:
            conn.execute(f"ALTER TABLE account_applications ADD COLUMN {col_name} {col_def}")

    idx_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_account_applications_one_active'"
    ).fetchone()
    idx_sql = (idx_row[0] or "") if idx_row else ""
    if "cancelled_at IS NULL" not in idx_sql:
        conn.execute("DROP INDEX IF EXISTS idx_account_applications_one_active")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_account_applications_one_active "
            "ON account_applications(customer_key) "
            "WHERE status IN ('DRAFT', 'PENDING_CONFIRMATION') AND cancelled_at IS NULL"
        )

    if "account_application_documents" in tables:
        doc_table_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'account_application_documents'"
        ).fetchone()
        doc_table_sql = (doc_table_row[0] or "") if doc_table_row else ""
        if "PASSPORT_DEMO" not in doc_table_sql:
            allowed_sql = ", ".join(f"'{item}'" for item in EXPANDED_APPLICATION_DOCUMENT_TYPES)
            conn.execute(
                f"""
                CREATE TABLE account_application_documents_v2 (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    application_id INTEGER NOT NULL,
                    customer_key TEXT NOT NULL,
                    document_type TEXT NOT NULL CHECK (document_type IN ({allowed_sql})),
                    storage_id TEXT NOT NULL UNIQUE,
                    media_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    validation_status TEXT NOT NULL DEFAULT 'LOCALLY_VALIDATED',
                    verification_status TEXT NOT NULL DEFAULT 'PENDING_EXTERNAL_VERIFICATION',
                    metadata_json TEXT,
                    UNIQUE (application_id, document_type),
                    FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO account_application_documents_v2 (
                    document_id, application_id, customer_key, document_type,
                    storage_id, media_type, size_bytes, content_sha256, uploaded_at
                )
                SELECT
                    document_id, application_id, customer_key, document_type,
                    storage_id, media_type, size_bytes, content_sha256, uploaded_at
                FROM account_application_documents
                """
            )
            conn.execute("DROP TABLE account_application_documents")
            conn.execute(
                "ALTER TABLE account_application_documents_v2 RENAME TO account_application_documents"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_account_application_documents_owner "
                "ON account_application_documents(customer_key, application_id)"
            )
        else:
            doc_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(account_application_documents)")
            }
            for col_name, col_def in (
                ("validation_status", "TEXT NOT NULL DEFAULT 'LOCALLY_VALIDATED'"),
                ("verification_status", "TEXT NOT NULL DEFAULT 'PENDING_EXTERNAL_VERIFICATION'"),
                ("metadata_json", "TEXT"),
            ):
                if col_name not in doc_cols:
                    conn.execute(
                        f"ALTER TABLE account_application_documents ADD COLUMN {col_name} {col_def}"
                    )

    if "account_application_events" in tables:
        ev_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(account_application_events)")
        }
        for col_name, col_def in (
            ("event_status", "TEXT NOT NULL DEFAULT 'INFO'"),
            ("actor_type", "TEXT NOT NULL DEFAULT 'CUSTOMER'"),
            ("application_status", "TEXT"),
            ("idempotency_key", "TEXT"),
            ("metadata_json", "TEXT"),
        ):
            if col_name not in ev_cols:
                conn.execute(
                    f"ALTER TABLE account_application_events ADD COLUMN {col_name} {col_def}"
                )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_account_application_events_idempotency "
            "ON account_application_events(application_id, idempotency_key) "
            "WHERE idempotency_key IS NOT NULL"
        )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_application_cancellations (
            application_id INTEGER PRIMARY KEY,
            customer_key TEXT NOT NULL,
            cancelled_from_status TEXT NOT NULL,
            cancellation_reason TEXT,
            cancelled_by_actor TEXT NOT NULL,
            cancelled_at TEXT NOT NULL,
            confirmation_method TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_application_mobile_otps (
            otp_id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            customer_key TEXT NOT NULL,
            phone TEXT NOT NULL,
            otp_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            mode TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            verified_at TEXT,
            invalidated_at TEXT,
            FOREIGN KEY (application_id) REFERENCES account_applications(application_id)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_account_application_mobile_otps_app "
        "ON account_application_mobile_otps(application_id, created_at DESC)"
    )


if __name__ == "__main__":
    initialize_database()
