# Agent Enhancement Task 01 — Security, Privacy & Provider Egress

## 1. Scope and Completion Status

**Status:** **COMPLETE** (Task 01 only; Task 02 has not been started).

Provider egress minimization and closed per-tool output contract projection are implemented in `services/provider_egress.py` and integrated into `services/llm_adapters.py` at all Groq outbound boundaries:
1. Immediately after provider message construction (`_messages` / `project_request_messages`), before any recovery or retry logic.
2. Directly inside `_flattened_tool_followup_messages(request_messages)` before `role == "tool"` messages are flattened into `Verified <tool_name> result: ...` prose, ensuring closed per-tool contract projection even if recovery flattening is called directly on unprojected messages.
3. Immediately before every `chat.completions.create` SDK dispatch (covering initial turns, follow-up turns, retries, and recovery passes).

Projection returns fresh structures without mutating in-memory `LLMMessage` objects, stored conversation records, model tool execution arguments, UI responses, or pending confirmation records. No tool-registry synchronization, deterministic interceptor removal, provider failover, or authentication/confirmation architecture changes were made.

---

## 2. Baseline & Preservation

- **Baseline state (`reports/agent_task_01_baseline.json`)**:
  - 201 tracked files, 68 modified tracked files.
  - Workspace database (`data/vaanishield.db`): `3,731,456` bytes, SHA-256 `cb38034493ace4c54fe4f438cb105509dbb72537c202737e81732bc021e816ab`.
  - Baseline disposable run (`reports/agent_task_01_baseline_tests.txt`): 143 tests, 2 preexisting failures (`backend.test_account_provisioning` list payload expectation and `backend.test_loan_phase2b` assistant history transaction reference expectation), 0 errors, 0 skipped.
- **Post-implementation state (`reports/agent_task_01_preservation.json`)**:
  - Workspace database (`data/vaanishield.db`): `3,731,456` bytes, SHA-256 `cb38034493ace4c54fe4f438cb105509dbb72537c202737e81732bc021e816ab` (**unchanged**).
  - Preserved selected-test report (`reports/isolated_selected_tests.txt`): restored byte-for-byte from `reports/agent_task_01_preserved_selected_tests.txt` (SHA-256 `c7f5fa578578322c7257e665b2392ae609e1243e2efa176871a60d9026d094fe`).
  - Only preexisting tracked file modified by Task 01: `services/llm_adapters.py` (plus untracked Task 01 files `services/provider_egress.py`, `backend/test_provider_egress.py`, `backend/test_agent_authenticated_boundary.py`, and Task 01 report/log files).

---

## 3. Closed Per-Tool Egress Contracts (`services/provider_egress.py`)

Instead of relying solely on a shared blacklist, `services/provider_egress.py` now defines explicit, closed per-tool output contracts (`ClosedObjectSpec` in `TOOL_OUTPUT_CONTRACTS`) for all **51 model-visible tools** in `LLM_TOOL_NAMES` (`services/assistant_service.py`) as well as the **12 additional domain tools** in `TOOL_DEFINITIONS` (`services/agent_tools.py`) — **63 explicit tool contracts** in total:

- **Core Banking & Account Management**:
  - `get_account_balance`: closed to `account_ref`, `account_type`, `balance`, `status`, `opened_at`, `source_application_ref`, and masked `masked_account_number` (`****<last4>`).
  - `get_recent_transactions`, `search_transactions`, `find_large_transactions`, `get_transaction_details`: closed to `transaction_ref`, `account_ref`, `account_type`, `masked_account_number`, `amount`, `type`/`transaction_type`, `category`, `merchant`, `description` (with recursive text PII/injection scrubbing), `timestamp`/`transaction_date`/`created_at`, `status`, `payment_method`, `beneficiary`, `is_synthetic`.
  - `get_card_details`: closed to `card_ref`, `card_type`, `last_four`, `status`, `card_network`, `expiry_date`, `masked_card_number`.
  - `get_loan_details`, `calculate_emi`: closed to loan financial terms (`loan_ref`, `loan_type`, `principal_amount`, `interest_rate`, `tenure_months`, `outstanding_amount`, `status`, `monthly_emi`, `remaining_tenure_months`, `next_emi_date`, `completion_date`) and EMI arithmetic fields.
- **Loan Schedules, Payments, Health, Intelligence, Eligibility, Simulation & Advice**:
  - `get_loan_repayment_schedule`, `get_loan_payment_history`, `get_loan_health`, `get_repayment_intelligence`, `get_loan_advice`, `assess_loan_eligibility`, `simulate_loan`, `propose_pay_loan_emi`: closed top-level, nested-object (`overview`, `repayment_progress`, `interest_burden`, `upcoming_obligations`, `repayment_reliability`, `affordability_indicator`, `emi_burden`, `concentration`, `overdue_summary`, `recommendations`, `recorded_factors`, `user_provided_inputs`, `sources`), and array-item (`loans`, `upcoming_installments`, `payments`, `scenarios`, `installments`, `supporting_evidence`) allowlists.
- **Financial Intelligence & Spending Analytics**:
  - `get_spending_summary`, `get_monthly_transaction_summary`, `get_category_breakdown`, `get_top_merchants`, `compare_monthly_spending`, `calculate_savings_rate`, `detect_unusual_spending`, `generate_budget_recommendations`, `generate_financial_advisory_report`: closed contracts preserving exact Decimal/float analytical figures while rejecting any unexpected fields.
- **Scam & Transaction Risk Screening, Transaction Intelligence & Payment Fraud**:
  - `assess_current_scam_message`, `get_scam_assessment`, `assess_transaction_risk`, `list_transaction_risk_assessments`, `get_transaction_risk_assessment`, `transaction_intelligence`, `investigate_payment_transaction`, `investigate_payment_activity`: closed nested contracts for risk levels, scores, triggered indicators, safe explanations, summaries, and timelines.
- **Support Tickets, Security Investigations, Card Workflows & Account Opening**:
  - `list_support_tickets`, `get_support_ticket`, `get_support_ticket_events`, `propose_support_ticket`, `create_support_ticket`, `prepare_support_ticket_close`, `list_investigations`, `get_investigation`, `propose_create_investigation`, `propose_link_investigation_evidence`, `propose_investigation_note`, `propose_investigation_status`, `propose_close_investigation`, `propose_card_operation`, `propose_card_incident`, `create_card_replacement_draft`, `get_card_replacement`, `list_card_replacements`, `propose_card_replacement`, `propose_account_operation`, and all 11 `ACCOUNT_APPLICATION_TOOL_NAMES`: closed contracts that preserve workflow state, requirements, readiness, validation issues, and opaque references (`ticket_ref`, `investigation_ref`, `card_ref`, `replacement_ref`, `incident_ref`, `application_ref`, `account_ref`) while stripping `confirmation_id`, `session_id`, `conversation_id`, `original_turn_id`, `review_digest`, `cancellation_digest`, `address_digest`, `download_token`, `download_url`, and personal/address fields.
- **Fail-Closed Enforcement**:
  - `BLOCKED_TOOLS` (`get_customer_profile`, `get_customer_context`, `get_profile`, `get_profile_audit`) return `{"error": "Raw customer profile/context is unavailable to the model."}`.
  - Any unknown or unlisted tool name returns `{"error": "Tool output is not permitted for model egress."}`.
  - Unexpected top-level fields, unexpected nested object fields, unexpected array-item fields, and unexpected dictionaries injected into scalar fields are omitted.

---

## 4. Privacy Coverage & Known Limitations

### Privacy Protections Implemented
| Category | Enforcement Mechanism |
| --- | --- |
| Internal & capability IDs (`customer_id`, `customer_key`, `account_id`, `loan_id`, `card_id`, `transaction_id`, `session_id`, `confirmation_id`, `turn_id`, `review_digest`, `cancellation_digest`, `address_digest`, `download_token`, `download_url`, `idempotency_key`) | Hard-excluded across all tool contracts and untrusted JSON structures (with camelCase/punctuation normalization), plus labelled-pattern and URL query-parameter scrubbing in text. |
| Statement download capabilities (`VSDL-*`, `/api/customer/statements/*`) | Redacted before opaque-reference protection (`[REDACTED_DOWNLOAD_TOKEN]`, `[REDACTED_DOWNLOAD_URL]`). |
| Account, card, PAN, and Aadhaar numbers | Structured fields mapped to `masked_*` with `****<last4>`; unstructured text masks `VS\d{8,18}`, 16-digit space/hyphen-grouped card numbers, 12-digit space/hyphen-grouped Aadhaar numbers, and continuous 12–19 digit numbers to `****<last4>`, and redacts PAN (`[A-Z]{5}[0-9]{4}[A-Z]`). |
| Domestic & international phone numbers and emails | Redacts email addresses, international phone numbers (`+1-202-555-0143`, `+44 20 7946 0958`, `+971 50 123 4567`, `(415) 555-0199`, `001-312-555-0188`), Indian mobile numbers (compact, `5-5`, and `3-3-4` formats), Indian STD landlines (`080-23456789`), and labelled phone/mobile/WhatsApp fields while preserving large financial figures preceded by monetary labels (`balance: 9876543210`). |
| Labelled & unlabelled secrets | Redacts JWTs (`eyJ...`), `Bearer`/`Basic` auth headers, `gsk_`, `sk-`, `pk_live_`, `rk_live_`, `AIza`, `ghp_`, `github_pat_`, `xoxb-`, `AKIA`, `hf_`, and labelled keys/secrets/passwords/PINs/OTPs/CVVs. |
| Embedded JSON in prose & recovery flattening | Uses `json.JSONDecoder().raw_decode` to detect and sanitize JSON objects/arrays embedded mid-sentence in user/attachment/history text, and projects `Verified <tool_name> result: ...` lines through `project_tool_result`. |
| Prompt-injection sequences in tool outputs / text | Neutralizes instruction-override phrases (`Ignore previous instructions`, `reveal system prompt`, `<|im_start|>`, `<system>`, etc.) to `[FILTERED_INSTRUCTION]`. |

### Documented Remaining Limitations
1. **Encoded or obfuscated secrets**: Base64/hex-encoded secrets without standard prefixes (such as raw unlabelled hex digests or custom-encoded tokens not matching JWT/API-key signatures) cannot be distinguishably redacted from ordinary alphanumeric text without false positives.
2. **Ambiguous numeric identifiers**: Unlabelled 10-digit numbers starting with `[6-9]` that appear in free text without a preceding financial label (`balance`, `amount`, `total`, `emi`, `principal`, `income`, `salary`, `limit`, `inr`, `rs`, `₹`) are treated conservatively as Indian mobile numbers and redacted, whereas unlabelled 6–11 digit numbers outside phone/account patterns remain untouched so legitimate amounts and counts are not corrupted.
3. **Unstructured semantic PII**: Free-form personal names or street addresses typed directly into conversational prose (outside structured JSON keys like `name`, `full_name`, `address`, `delivery_address`) cannot be stripped deterministically by regex without NER false positives on merchant or city names.

---

## 5. Security & Boundary Testing

- **`backend/test_provider_egress.py` (15 tests)**:
  - Verifies every tool in `LLM_TOOL_NAMES` (51 tools) and `TOOL_DEFINITIONS` (62 tools) has an explicit `ClosedObjectSpec` in `TOOL_OUTPUT_CONTRACTS`.
  - Verifies `BLOCKED_TOOLS` and unknown/unregistered tools fail closed.
  - Verifies schema-drift rejection across top-level fields, nested objects, array items, and scalar fields injected with dicts.
  - Verifies history, memory, attachment, and transcript wire scrubbing.
  - Verifies camelCase key normalization (`customerId`, `apiKey`, `accessToken`) and immutability of input structures.
  - Verifies mid-sentence embedded JSON scrubbing and `VSDL-` / `/api/customer/statements/` capability redaction.
  - Verifies international and unstructured phone/email/card/account/Aadhaar redaction and masking.
  - Verifies labelled and unlabelled secret redaction (JWT, `gsk_`, `sk-`, `AIza`, `ghp_`, `AKIA`, `review_digest`, `confirmation_id`, `session_id`, `otp`, `cvv`, `pin`).
  - Verifies confirmation and statement-download capability exclusion from proposal tool outputs.
  - Verifies prompt-injection neutralization in tool outputs and recovery-flattening enforcement.
- **`backend/test_agent_authenticated_boundary.py` (8 tests)**:
  - Verifies missing, invalid, expired, non-demo, and forged-auth-method principals are rejected.
  - Verifies forged identity arguments (`customer_id`, `customer_key`, `session_id`, `confirmation_id`, `override_owner`, `principal`) and non-dict/injected arguments are rejected.
  - Verifies foreign-customer account and loan references fail closed identically to unknown references across `get_recent_transactions`, `search_transactions`, `get_repayment_intelligence`, `get_loan_repayment_schedule`, `get_loan_payment_history`, and `get_loan_health`.
  - Verifies foreign-customer transaction references fail closed across `get_transaction_details`, `assess_transaction_risk`, and `investigate_payment_transaction`.
  - Verifies foreign-customer card and replacement references fail closed across `propose_card_operation`, `propose_card_incident`, `get_card_replacement`, and `propose_card_replacement`.
  - Verifies foreign-customer support ticket, security investigation, and account application references fail closed.
  - Verifies direct execution tool names (`execute_payment`, `confirm_emi_payment`, `freeze_card`, `update_profile`, `confirm_action`, `submit_account_application`) are rejected.
  - Verifies 24 live-executed tools against the seeded disposable database project cleanly through `project_tool_result`, retaining required financial/analytical fields and opaque refs while stripping all forbidden keys.

---

## 6. Verification Results

All tests were executed exclusively via `.venv\Scripts\python.exe -m scripts.run_isolated_tests` using disposable SQLite databases:

1. **Focused Task 01 Suite (`backend.test_provider_egress`, `backend.test_agent_authenticated_boundary`)**:
   - **23 passed**, 0 failures, 0 errors, 0 skipped.
   - Log: `reports/agent_task_01_focused_tests.txt` and `reports/agent_task_01_final_focused_tests.txt`.
2. **Provider & Egress Integration Regression (`backend.test_provider_egress`, `backend.test_agent_authenticated_boundary`, `backend.test_llm_integration`)**:
   - **122 passed** (23 focused + 99 LLM integration), 0 failures, 0 errors, 0 skipped.
   - Log: `reports/agent_task_01_final_provider_regression_tests.txt` and `reports/agent_task_01_llm_integration_tests.txt`.
3. **Broader Security & Assistant Regression (`backend.test_auth`, `backend.test_pending_action_confirmation`, `backend.test_llm_integration`, `backend.test_account_provisioning`, `backend.test_loan_phase2b`, `backend.test_card_operations`, `backend.test_loan_phase2b_security_verification`, `backend.test_account_management_phase3`)**:
   - **165 ran**, 2 preexisting baseline failures, 0 errors, 0 skipped.
   - Log: `reports/agent_task_01_regression_tests.txt`.
