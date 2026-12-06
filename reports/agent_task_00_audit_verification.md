# Task 00 ? Independent audit verification

Audit and planning only. Source inspection and static AST evaluation; no application imports, provider calls, database connections or runtime workflow tests. Findings describe the current working tree, not a deployed system. The reference report has stale line references and incorrectly locates the LLM allowlist in agent_tools.py.

## Exact registry reconciliation

TOOL_DEFINITIONS / get_available_tools: **62 entries, 62 unique names**. LLM_TOOL_NAMES in assistant_service.py: **51 unique names**. _llm_tool_catalog intersects these: **49 actual catalog entries**. Duplicate registered names: **none**.

Registered but omitted from the allowlist (13): assess_loan_eligibility, create_card_replacement_draft, get_card_replacement, get_customer_context, get_customer_profile, get_loan_advice, investigate_payment_activity, investigate_payment_transaction, list_card_replacements, propose_card_incident, propose_card_replacement, simulate_loan, transaction_intelligence.

Allowlisted but lacking registered definitions (2): `get_loan_payment_history`, `propose_pay_loan_emi`. Both have dispatcher branches; they are not absent implementations. No generated catalog entry is unregistered because catalog construction iterates definitions. Arithmetic: 62 - 13 = 49; 51 - 2 = 49. Per-turn catalogs can be smaller still. Equality of registry and allowlist is an inappropriate invariant: deliberate exclusions are necessary.

## Security verification

The claimed model-supplied customer-ID override is rejected for the inspected authenticated path. backend/assistant_routes.py injects get_authenticated_principal; execute_tool (agent_tools.py:585) requires CustomerPrincipal, verifies method/expiry/demo membership, resolves the profile by principal.customer_key and derives customer_id locally. Most branches validate argument keys. The model does not supply the principal. Do not replace this with a customer_id argument overwrite.

Every dispatched tool crosses this principal gate. Banking/financial reads use its derived customer_id; support, investigations, application, card, transaction intelligence and payment services receive principal context. Account resolution uses customer plus account_ref; card_operations joins owner.customer_key and card_ref; loan_payment_service resolves owned loans/accounts and binds confirmations to session/conversation/turn; transaction_intelligence_service queries customer_key, including account-specific queries. These are consistent tenant-scoping patterns, not proof that every branch is bug-free. Internal numeric-ID banking functions rely on trusted callers rather than independently authenticating sessions. Revocation checks are stronger in account/card mutation services than in the generic dispatcher; authenticated API entry remains essential. No cross-tenant exploit was established.

Additional compatibility concern: execute_tool still restricts principals to DEMO_CUSTOMER_KEYS. Validate intended access for provisioned/non-demo customers before extending the agent.

Privacy finding is partly rejected: banking_service returns account_number, but assistant_service._safe_value masks account-number fields and strips internal IDs recursively before model result serialization. Card text redaction also exists. The assertion that raw structured account numbers necessarily reach Groq is unsupported. get_customer_profile and get_customer_context are deliberately not in the model catalog; their phone/profile data cannot be assumed to flow through those tools today.

Groq can receive user text/transcripts, selected conversation history, selected memory, document context, schemas and serialized tool results. Balances, amounts, merchants, dates and transaction descriptions can be necessary tool-result content. Free text may contain phone numbers or other PII; no comprehensive phone/free-text minimization boundary was established. This is a confirmed coverage gap, not evidence of a specific leaked phone number or legal non-compliance. Add provider-boundary request projection covering history, attachments, memory and tool results, plus per-tool minimum-field projections. Keep exact numbers needed for requested financial reasoning; do not blindly redact all amounts.

Keep actual payment execution, final application submission, password/credential operations, raw document/storage access, raw profile/context dumps, unrestricted profile writes and bearer statement-download tokens outside LLM control. Expose narrowly scoped reads and proposals only after review; final confirmation stays server authenticated.

## Orchestration verification

_process_turn (assistant_service.py:8167 onward) evaluates seven handlers in order: payment_fraud_turn, transaction_turn, advisor_turn, eligibility_turn, simulation_turn, run_card_turn, account_management_turn. A non-None result suppresses later handlers and the LLM. Attachments/scam intent bypass this chain. This confirms a structural compound-intent starvation risk; exact natural-language examples need regression reproduction, not assumed universal failure.

Removing handlers now would lose payment investigations, transaction filtering/reporting, loan advice/eligibility/simulation, card status/security/replacement flows, account disambiguation/statements/security proposals. Several corresponding tools are absent from the catalog. Account application and support workflows also intercept within _llm_response; seven is not the total count of all deterministic branches.

Account Management Phase 1?3 lacks registered model contracts for account detail, statements, freeze/unfreeze proposals, security audit and profile read/update/audit. Statements, clarification and account security already work through account_management_assistant; missing registration does not mean missing user functionality. Proposed names in Gemini are conceptual, not necessarily existing function names. Profile service APIs exist, but should not be exposed as unrestricted model writes.

_required_tools_for_question selects regex-based requirements; _multi_read_plan only handles eligible bounded read combinations and runs up to five workers. Its deterministic formatted response bypasses the LLM, intentionally preserving verified numbers and availability. Other requests enter a genuine bounded multi-round loop: tool outputs are appended to messages, enabling dependent calls within the scoped catalog. It is inaccurate to say the model only extracts parameters or that all read-only requests bypass it. required tool choice is conditional; final response may receive no tools. Scope prevents arbitrary operations but cannot expand to an omitted domain during a turn.

Pending actions are structured proposals bound to authenticated context; explicit confirmation endpoints execute them. Preserve expiry, ownership, idempotency, cancel/reject, session/conversation/turn binding and no-execution-on-chat-yes behavior during migration. Draft creation and reference initialization mean some nominal read/preparation paths can write; classify effects explicitly before parallelization.

## Memory, reliability and voice

conversation_service scopes conversations by customer_key, persists turns and supports client-turn deduplication. Memory extraction uses older turns, structured parsing, bounded selection and conditional updates; selected memory is explicitly labelled untrusted context. Gating for active drafts, attachments/scam and support editing is real but protective, not evidence that all ticket owners permanently lose memory. Multiple workflow stores represent distinct lifecycle state; wholesale merging is unjustified. Cross-session personalization is an enhancement requiring retention/privacy decisions.

Groq adapter has bounded retries, deadlines, concurrency slots, transient-error handling and tool-format recovery. Orchestration retries a too-large request after compaction, bounds rounds by catalog/configuration and tracks duplicate call signatures. There is no general safe retry policy for arbitrary mutations; adding one would risk duplicate actions. Automatic Gemini failover is not wired, but provider errors are classified, saved and mapped to safe API statuses (default 503), contradicting the blanket 500 claim. Preserve primary Groq; failover is a separate policy decision.

SQLite uses separate standard connections; no WAL pragma was found in the central connection factory. This establishes a configuration fact, not a reproduced lock defect. Read paths can initialize references, so concurrency tests should include these writes. No workspace database was opened to determine its persisted journal mode.

Voice uses Prisma V3 and the speech adapter's Timbre V2.5 path. gnani_speech also contains another synthesis function; its presence does not change the selected adapter. voice_capture/voice.js already returns to standby after playback and handles native ended events. The universal manual-click/absent-hands-free claim is rejected. Browser permissions, hidden tabs, autoplay and language-specific spoken-content quality still need browser validation. No provider configuration changes are proposed by this task.

## Inspected source and limits

Inspected reference report; services/agent_tools.py; assistant_service.py; llm_adapters.py; banking_service.py; account_management_assistant.py; account_security_service.py; profile_service.py; card_operations.py; card_privacy.py; loan_payment_service.py; transaction_intelligence_service.py; conversation_service.py; database.py; gnani_speech.py; speech_adapters.py; backend/assistant_routes.py; frontend/components/voice_capture/voice.js. Inspected tests/reports by inventory; no claim of executing regression suites. Static catalog evaluation used AST assignments only, without importing application modules.

Next task: approval-gated Task 01, egress minimization contract and authenticated-tool boundary regression tests, followed by catalog reconciliation. Unresolved: non-demo customer access policy; approved external data fields/retention; actual compound-query failure rates; full branch ownership matrix; performance under concurrent reference initialization; whether secondary-provider fallback is desired. No confirmed customer-ID override vulnerability.

Database SHA-256 before/after: `cb38034493ace4c54fe4f438cb105509dbb72537c202737e81732bc021e816ab`. This differs from an older isolation-task baseline because this audit uses the current tree; no restoration was attempted. No workspace DB writes, reseed, provider changes, application edits, Git mutations or deployment. Await approval.
