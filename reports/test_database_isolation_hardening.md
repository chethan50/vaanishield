# Test Database Isolation — Audit and Hardening

Implemented fail-closed database access for automated tests, a verified disposable
test launcher and project-environment startup protection. No financial feature,
assistant behavior, loan workflow, frontend, provider or credential configuration
was changed. The existing incident records were not removed, restored or edited.

## Root cause and inspected paths

`services/database.py` previously used an unconditional workspace `DB_PATH` and
opened it directly with `sqlite3.connect`. Conversation persistence obtains that
connection normally and commits user/assistant turns. The test framework itself
did not designate a different database.

`backend/test_phase3_refinements.py` has no database fixture for several orchestration
tests. Direct execution therefore persisted conversations in the workspace database.
The earlier disposable wrapper was safe only when callers remembered to invoke it;
module-local `patch(database.DB_PATH, ...)` fixtures were not an execution-wide rule
and did not automatically propagate into Python children.

Inspected the database and seed path handling, conversation connection/transaction
management, auth/session code, existing fixtures/configuration, raw SQLite callers,
all `scratch/run_*checks.py` wrappers and other scratch/report scripts. An inventory
of 74 persistence-related test modules is in
`test_isolation_test_path_inventory.json`. Its fixture hints are audit leads, not
proof of safety: inherited fixtures and raw SQLite tests require runtime checks too.

Unsafe execution categories identified:

- Unittest/pytest discovery or direct module invocation without a fixture.
- Imported persistence functions still resolving the module's default database.
- Raw `sqlite3.connect`, cached imported connect aliases or `_sqlite3.connect`,
  bypassing an application-only connection check.
- Child processes losing a module monkeypatch or replacing their environment.
- URI/relative/symlink/junction/hard-link aliases of the protected database.
- SQL `ATTACH` or `VACUUM INTO`, which can open a destination without a Python
  `sqlite3.connect` call.
- Unnamed/unregistered paths and malformed inherited test configuration.

The benchmark script in `reports/benchmark_assistant_latency.py` explicitly uses a
temporary fixture. `scratch/test_loan_prompts.py` is test-like and now cannot default
to workspace access. `scratch/inspect_loans.py` is a manual inspection script with
a raw workspace connection, not a safe test runner; it is blocked inside test
execution. It was inspected, not executed or modified. Tests must use the canonical
launcher rather than treating an arbitrary scratch script as an isolated fixture.

## Safeguards introduced

### Central path and designation checks

`services/database_test_isolation.py` detects test execution from framework/command
context, test-module stack frames or inherited isolation state. Activation is latched
for the process. Protection does not require an environment variable to have been
set by the developer.

`database.get_connection()` validates its current path before calling SQLite. This
also catches ordinary monkeypatch mistakes and imported persistence functions.
During tests, allowed file databases must be inside an observed disposable temporary
directory or an explicitly verified inherited designation. `:memory:` is allowed.
Unregistered workspace/scratch paths and fallback to the real database are rejected.

Paths are decoded and resolved, including SQLite file URIs, percent escapes, relative
segments, symlinks and Windows path conventions. Protected data-directory paths are
denied, and existing-file identity checks reject hard-link aliases. A same-named file
inside a genuinely disposable root is not confused with the workspace database.

The canonical launcher designates a newly observed temporary root and database before
loading tests. A random marker file plus resolved root/target validates inherited
configuration. Missing/invalid markers, incomplete configuration, targets outside
the designated root and attempts to designate a normal preexisting directory fail
closed. Ordinary per-test TemporaryDirectory/mkstemp fixtures remain supported without
requiring edits throughout the suite.

### SQLite-level protection

A Python audit hook checks SQLite connection events, covering normal, cached and
native SQLite connect functions. Real protected-path connections are rejected before
SQLite opens the file. Imported modules cannot bypass the safeguard merely by
calling SQLite directly.

The SQLite handle audit event occurs before connection initialization. A test-only
C-return observer installs an SQLite authorizer after initialization; it preserves
and chains an existing profiler and installs thread coverage for new workers.
The authorizer validates `ATTACH` and `VACUUM INTO` destinations as well. Test-only
filesystem audit checks also block writable opens, truncation, removal, renaming and
metadata mutation of the protected database and its SQLite sidecars. This catches
accidental test copy/cleanup operations that do not use SQLite; source reads for the
disposable copy stay allowed. Direct
`sqlite3.Connection(...)` construction is blocked during tests; callers must use
`sqlite3.connect` or `database.get_connection` so initialization can be guarded.
A thread whose SQLite guard is installed too late fails before opening a connection
instead of proceeding without protection.

### Startup, imports and children

The project virtualenv now contains a small dependency-free
`vaanishield_test_isolation.pth` startup hook. This is necessary because this Windows
Python did not load a repository-root `sitecustomize.py` by default. The tracked,
idempotent installer is `scripts/install_test_safeguard.py`; it refuses to modify a
global interpreter or overwrite a different existing hook. No package was installed.
The hook is environment-local and is intentionally listed separately from Git files.

Package bootstrap imports (`services`/`backend`), root `conftest.py` and
`sitecustomize.py` provide additional entry points. Python children receive isolation
state and a root bootstrap path even if a caller supplies a replacement environment.
Interpreter switches disabling startup/environment hooks (`-I`, `-S`, `-E`, including
combined forms) are rejected for Python test subprocesses. Multiprocessing spawn
inherits the verified disposable designation; this is tested on Windows.

Normal production/application database selection is unchanged. No test marker is
required for the app, no new production database setting was introduced and no
authorizer/profiler restriction is activated for ordinary application execution.
The original workspace default is confirmed through pure resolution/mocked probes,
without opening it for a write test.

### Canonical runner and old entry points

`scripts/run_isolated_tests.py` creates and verifies a disposable root, copies the
workspace database using a source-read-only file copy, then initializes **only the
copy**. It configures database/seed paths and a temporary KYC destination before
loading tests. Explicit module or test names are supported. Each fixture may create
its own registered temporary database; imported default-path tests use the verified
outer copy. No migration, seed operation or SQLite write touches the source file.

All seven historical `scratch/run_*checks.py` launchers delegate to this central
implementation, retaining their report prefixes. This removes duplicated isolation
logic. Direct execution without a valid fixture fails rather than silently choosing
the workspace database; tests needing legacy data should use the copy launcher.

## Files changed

Existing files:

- `services/database.py`: central pre-connect verification and test-only default
  selection; normal application default retained.
- `services/__init__.py`, `backend/__init__.py`: import/bootstrap coverage.
- `backend/test_task1_support_workflow.py`: close one test-owned read connection
  explicitly before temporary-directory cleanup. Its SQL, application behavior and
  assertions are unchanged; the full run exposed a genuine unclosed-handle teardown
  error on Windows.
- Seven historical runners: `run_account_ux_checks.py`,
  `run_card_foundation_checks.py`, `run_card_replacement_checks.py`,
  `run_loan3c_checks.py`, `run_loan3d_checks.py`, `run_loan3e_checks.py`,
  `run_transaction1_checks.py` under `scratch/`.

New files:

- `services/database_test_isolation.py`
- `sitecustomize.py`, `conftest.py`
- `scripts/run_isolated_tests.py`, `scripts/install_test_safeguard.py`
- `backend/test_database_isolation.py`
- `scratch/verify_isolation_preservation.py`
- Audit, preservation, test and diff artifacts under `reports/` and snapshots under
  `scratch/isolation_baseline/`.

Installed environment hook:
`.venv/Lib/site-packages/vaanishield_test_isolation.pth`. Its content is generated
by the tracked installer; recreate it when rebuilding the virtualenv.

No transaction-intelligence, assistant, loan, banking or frontend source was edited.

## Verification and exact results

Final verification:

| Run | Tests | Result | Evidence |
| --- | ---: | --- | --- |
| Focused isolation, transaction intelligence, conversation, legacy refinement and fixture cleanup | 49 | All passed; 0 skipped (19.654 s) | `test_isolation_focused_tests.txt` |
| Ordinary unittest startup without manual isolation environment | 2 | All passed (0.027 s) | `test_isolation_direct_startup_tests.txt` |
| Historical transaction runner delegation | 1 | Passed (0.019 s) | `transaction1_selected_tests.txt` |
| Full frontend suite, browser tests enabled | 239 | All passed; 0 skipped (461.340 s) | `isolated_frontend_tests.txt` |
| Full backend suite after fixture connection cleanup | 755 | 753 passed, 2 failures, 0 errors, 0 skipped (363.897 s) | `isolated_backend_tests.txt` |
| Isolated rerun of the backend EMI assistant failure | 1 | Passed; 0 skipped (0.914 s) | `test_isolation_emi_diagnostic_tests.txt` |

The focused run includes all 16 dedicated isolation tests. Counts overlap with the
broad suites and must not be added as a count of distinct tests. No pytest suite
was executed; `conftest.py` supplies startup coverage for future pytest runs.

Dedicated probes cover successful explicit/registered disposable connections,
memory databases, invalid/unregistered paths, incomplete configuration/designation,
resolved aliases and hard links, optional OS-supported symlinks, real workspace-path
rejection with the connect function mocked, normal conversation persistence import,
raw/cached/native connect functions against a disposable protected sentinel,
`ATTACH`/`VACUUM INTO`, worker threads, subprocess replacement environments,
startup-hook disable flags, multiprocessing spawn and old-runner delegation.

The actual workspace rejection test never opens the real database for a write
attempt. It patches the selected path and intercepts the SQLite call, then asserts
the call was never reached. Raw SQLite/SQL-destination probes use disposable
sentinels as the mocked protected target. Production behavior probes resolve paths
only. `backend.test_phase3_refinements` was run only through the disposable launcher,
never directly.

Two safe tests also pass under ordinary direct `python -m unittest` without a
manual environment setup: registered disposable execution and intercepted workspace
rejection. A nonexistent conversation-test module was corrected during verification;
that loader error was not a database-safety failure. Initial guard-development
errors occurred against disposable copies only and were corrected before integration.

Broad-suite logs retain existing failures/warnings. Only the identified fixture's
connection lifetime was corrected; no assertions or financial/assistant behavior
were changed to force a pass. The initial broad run's Windows temporary-database
cleanup error is retained in `isolation_before_fixture_close_backend_tests.txt`.
The preoptimization frontend run was stopped because of profiling overhead; its
partial log is retained. Final compatibility runs use the optimized observer and
constant-time registered-root membership checks. Standalone live Prisma/Timbre diagnostic probes
are excluded by the existing discovery convention; ordinary speech tests still run.
No live provider request is required by this task.

Outstanding functional failures, separately from isolation verification:

1. `backend.test_account_provisioning.AccountProvisioningTests.test_full_password_authenticated_api_workflow_and_account_listing`:
   the account-list response includes `account_ref`, while the provisioning payload
   compared by the existing assertion omits it. This failed in the earlier broad
   runs too. Account feature code and the assertion were left unchanged.
2. `backend.test_loan_phase2b.TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history`:
   the final broad run returned no initial pending action. This test passed in the
   preceding full backend run and passed when rerun alone through the disposable
   launcher. Its intermittent/suite-context cause remains unresolved; no isolation
   exception occurred. Loan, assistant and financial behavior were not changed to
   obtain a passing result.

The earlier full backend run had 755 tests, 1 failure and 1 teardown error
(712.388 s). The test-owned connection close removed that teardown error: the final
run has zero errors. Its original log remains available for comparison.

## Workspace database, incident and Git preservation

The real database was accessed only by read-only hashing and `mode=ro` incident
verification. All SQLite test operations used memory/disposable databases or were
blocked before connection.

Before SHA-256:
`1ba4bbf86dd27a596215ef6a994a505b007b1b335221d92bb981095575f89d26`

After SHA-256:
`1ba4bbf86dd27a596215ef6a994a505b007b1b335221d92bb981095575f89d26`

Final incident checks are recorded in `reports/test_isolation_preservation.json`.
The source database hash matches the
baseline, all six identified turn rows have identical per-row hashes and all five
associated conversations remain present. The incident report identifies six matched
turns across five conversations; no incident data, including other window records,
was deleted or repaired. Whole-file identity additionally covers every financial,
customer, account, transaction, loan, card, password and conversation record.

The preservation manifest covers 599 preexisting Git-listed/private files. None are
missing. The 16 private database/KYC/audio files are unchanged. Only the intended
database/test-infrastructure source and runner files changed; previous reports and
feature code remain intact. Provider/credential/.env files were not edited.
Python AST checks and `git diff --check` pass.

Final status includes 66 modified tracked files and 419 untracked files, including
the substantial work already present before this task. Full path listing:
`reports/test_isolation_final_git_status.txt`. Task-only reviewed diff:
`reports/test_isolation_incremental_diff.txt`. Static inventory:
`reports/test_isolation_test_path_inventory.json`.

No stage, commit, push, reset, clean, revert, rebase, Git deletion, deployment,
workspace migration/reseed/restore or incident cleanup was performed.

## Recommended safe commands

After creating/recreating this project's existing virtualenv, install or verify the
startup hook once (no dependency installation):

```powershell
.\.venv\Scripts\python.exe -m scripts.install_test_safeguard
```

Preferred targeted command, including the previously unsafe module on a copy:

```powershell
.\.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_database_isolation backend.test_transaction_intelligence_phase1 frontend.test_transaction_intelligence_phase1 backend.test_conversations backend.test_conversation_api backend.test_phase3_refinements backend.test_task1_support_workflow.Task1SupportWorkflowTests.test_08_cancellation_creates_zero_tickets_and_blocks_button_confirm
```

Broad suites:

```powershell
.\.venv\Scripts\python.exe -m scripts.run_isolated_tests backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend
```

Read-only preservation verification:

```powershell
.\.venv\Scripts\python.exe scratch/verify_isolation_preservation.py
```

Ordinary fixture-backed unittest/pytest runs are guarded, but the canonical launcher
is preferred because it verifies configuration before loading tests and provides
legacy default-path tests with a disposable copy. Do not run the unsafe legacy
module directly, disable startup hooks or remove isolation state to bypass a block.

## Remaining limitations

This is a fail-closed accidental-write safeguard within Python test execution, not
an OS sandbox against hostile code. Deliberately removing audit/profile/authorizer
hooks, native extensions, inherited writable file handles, external SQLite tools or launching
an unrelated interpreter outside the project bootstrap are not claimed to be
contained. Such execution requires separate OS-level filesystem isolation.

Recreated virtualenvs need the tracked hook installer; package/conftest/central
connection checks remain fallback protection, but they are not a substitute for
early bootstrap of raw SQLite-only standalone scripts. Non-test manual inspection
or real application commands intentionally retain their normal database behavior.
Unregistered custom fixture paths are rejected and must be designated safely rather
than whitelisted by filename. No known supported test-runner path silently falls
back to the workspace database.

The test-only observer adds profiling overhead; it is needed to authorize SQLite
destinations after native connection initialization. Ordinary application execution
does not enable that observer. Functional test failures are reported separately
above. The EMI assistant failure's underlying cause has not been established; it
was not reproduced by the isolated diagnostic rerun.

Stopped after isolation hardening for review. Payments Phase 2 and other features
were not started.
