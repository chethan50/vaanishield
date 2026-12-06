# Vaani AI Agent Enhancement ? Master implementation plan

## Executive assessment

Retain the existing authenticated, confirmation-driven banking workflows. The audit correctly identifies catalog drift and routing limitations, but overstates security bypass, missing resilience and absent hands-free behavior. Independent reconciliation is 62 registered / 51 allowlisted / 49 exposed, with 13 omissions and two phantom allowlist entries. See agent_task_00_audit_verification.md for exact names and source evidence. This is a static assessment, not a production certification.

## Verified, corrected and additional findings

Verified: incomplete catalog, first-handler-wins routing, regex-constrained scope, deterministic parallel-read path, conditional memory extraction and no automatic secondary-provider failover. Corrected: customer identity is server-derived; structured account numbers are masked; provider retry/error handling exists; genuine multi-step tool reasoning exists; hands-free rearming exists. Unsupported: measured latency multipliers, universal 500 errors, arbitrary permanent memory blocking, confirmed SQLite locking and regulatory non-compliance. Additional: two implemented dispatch branches lack catalog definitions; demo-only dispatcher access; effectful draft/reference preparation must not be labelled pure reads.

## Priorities and dependency sequence

| Priority / task | Deliverable and acceptance gate | Dependencies | Likely files |
| --- | --- | --- | --- |
| P0 / 01 | Define and enforce minimum-data provider request contracts; mock outbound requests containing nested PII, free text, attachments and history. Preserve trusted principal and confirmation boundaries with adversarial tests. Resolve intended non-demo customer policy. | Approval and data-policy decisions | assistant_service.py, llm_adapters.py, agent_tools.py, security/privacy helpers, backend tests |
| P1 / 02 | Single reviewed tool metadata source: schema, handler, exposure reason, effect class, ownership contract. Restore the two missing definitions if approved; expose omitted safe tools selectively. Assert catalog subset/unique names/handler coverage, never blanket equality. | 01 | agent_tools.py, assistant_service.py, tests |
| P1 / 03 | Model-facing account detail/statement/security/profile contracts with opaque references and narrow projections. Mutations remain proposals; download tokens bypass model context. Preserve account-choice clarification and EN/HI/KN behavior. | 01?02 | account_management_assistant.py, account_security_service.py, account_statement_service.py, profile_service.py, agent_tools.py, tests |
| P1 / 04 | Compound request coordinator with explicit unresolved-intent tracking. Wrap existing handlers as workflow adapters, evaluate in shadow mode, then migrate one domain at a time. Dependent tools remain sequential; independent pure reads may run concurrently. | 02?03 | assistant_service.py, domain assistant modules, llm_interfaces.py, tests |
| P2 / 05 | Reliability budgets and instrumentation: safe read retries, deadlines, partial results, cancellation and concurrency tests. Evaluate SQLite modes on disposable DBs. Secondary-provider failover requires a separate explicit decision. | 01?04 | llm_adapters.py, assistant_diagnostics.py, database.py only if evidence supports change, tests |
| P2 / 06 | Typed memory policy and context projection; separate workflow state from durable preferences. Keep untrusted memory non-authoritative, test expiry and cross-customer isolation. | 01, 04 | conversation_service.py, assistant_service.py, tests |
| P3 / 07 | Browser voice continuity and multilingual spoken-number verification; optimize based on measurements. Extend existing standby lifecycle rather than build another one. | 04?06 | voice_capture/voice.js, speech_adapters.py, frontend browser tests |

P0 denotes boundary assurance before expanding exposure, not a claim that a cross-tenant exploit was confirmed. Do not implement all 13 omissions indiscriminately. Do not remove interceptors before equivalent state transitions and confirmation behavior pass regression tests.

## Test strategy

Use the verified disposable launcher: `.\.venv\Scripts\python.exe -m scripts.run_isolated_tests <module names>`; use backend/frontend suite selectors for broad regressions. Never invoke unsafe legacy tests directly. Snapshot current failures on disposable databases before implementation. Avoid live providers: deterministic fake model tool sequences and captured outbound requests verify security, dependent planning and error handling.

Test foreign/unknown references, forged identity arguments, expiry/revocation, non-demo principals, malformed tool JSON, duplicate/replayed calls, mutation confirmation and cancellation. Verify metadata coverage using set differences; hidden tools need documented reasons. Exercise compound EN/HI/KN prompts across all seven workflows, including multiple sensitive intents, ambiguity, active drafts and attachment/scam interruptions. Assert no partial intent silently disappears and no model output executes a payment.

Include provider 429/503/413/timeouts, bounded retries, total latency budgets, parallel-read partial failures, no duplicate mutations, conversation deduplication and concurrent reference initialization. Browser tests cover playback ended/error, permissions, background tabs, wake rearming, interrupted TTS and spoken financial figures. Hash workspace DB before/after tests and preserve unrelated failures separately.

## Risks and rollback

The main migration risks are accidental exposure of raw data, repeated writes from retries, lost account/card clarification state, and relaxed confirmations. Introduce per-domain routing switches and keep old workflow adapters available until parity is demonstrated. Roll back by disabling the new route/catalog exposure through reviewed configuration, retaining persisted pending-action formats; do not reset Git or restore the workspace database. No schema migration is assumed by this plan. Changes requiring one need a separate disposable migration/compatibility review.

Keep Groq primary, Prisma V3 STT and Timbre V2.5 TTS. No Evon. Do not activate Gemini automatically as part of this audit. Actual runtime performance and residual ownership coverage remain validation work; source inspection alone cannot establish them.

## Approval boundary

Task 00 complete as documentation only. Approve Task 01 scope before implementation. No application code, database or provider configuration changes were made.
