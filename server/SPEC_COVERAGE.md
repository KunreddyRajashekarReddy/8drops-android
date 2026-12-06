# Spec coverage: what this prototype does and does not do

## v3 changes you asked for, and how they differ from the spec

| Change | Why | What keeps it safe |
|---|---|---|
| **Inline spoken confirmation** (the spec says separate push-to-talk) | Feels natural, like v1 | The server checks the caller's own speech transcript, never the agent's judgement. A code counts only after the agent finishes reading it. The mic pauses while agent audio plays. A casual "yes" is rejected, and negation cancels. Max 3 tries, 90 s, single use. The hold button is still available. |
| **2-digit code** (the spec doesn't fix a length) | Quicker to say | A 1-in-64 chance per guess, plus the exact action word, max 3 attempts, and expiry |
| **Auto-verification** (the spec wants staff verification) | Less staff involvement | Logged as `request_auto_verified`. `AUTO_VERIFY=false` restores the staff step. |
| **Direct connect: a 9th tool, `set_contact_sharing`** | Family and donor coordinate directly | Contacts are exchanged only after both consent. Donors are still not counted as units. The no-payment message is shown. The exchange is audited. Fictional numbers only. |
| **Donor voice call agent** | Natural donor reply | The appointment is fixed by the call, not by the model. Consent to share is asked explicitly. |

Tests: `tests/test_v3.py` (8 tests). All 38 tests pass.


Spec: *Blood Voice AI — Architecture and Requirements*. "Tested" means covered by `python -m unittest -v` (38 tests in v3, run without Google calls). "Not run" means the code exists, but it has not been run against Gemini in this build: you must run it with your key.

| Spec area | Status in this prototype | Evidence |
|---|---|---|
| 8 tools, exact names, params and types (section 10) | Done | `app/toolspec.py`, `app/tools.py`, `tests/test_toolspec.py` (also checks the ADK-generated schema) |
| No model-callable confirmation tool | Done | `test_no_model_callable_confirmation_tool` |
| Structured results: status, ids, error codes, next_step | Done | `engine.as_result` |
| `create_blood_request` = draft only; staff verification before allocation | Done | `test_new_request_is_draft_and_cannot_be_reserved` |
| Clarify bare "positive", "O"/"B" without Rh, "bottles", "tomorrow", ambiguous hospital | Done | `test_clarifies_instead_of_guessing` |
| Spoken authorisation: proposal bound to session, request id + version, exact ids, kind, scope, expiry, nonce | Done | `action_proposals` table, `_create_proposal` |
| Challenge read aloud; separate push-to-talk audio validated outside the agent | Done (UI + `/confirm/{aid}`); live transcription **not run** | `static/index.html`, `app/confirmation.py` |
| Reject silence, casual yes, negation, wrong code, wrong action, stale, expired, replay, other session | Done | `test_challenge_validator`, `TestAuthorization` |
| 90-second English challenge; max 3 attempts | Done | `CHALLENGE_TTL_S`, `MAX_CONFIRM_ATTEMPTS` |
| Single-use, atomic execution, idempotency key, audit | Done | `test_duplicate_execution_is_idempotent` |
| Recheck stock, consent, outstanding at commit; new scope needs new confirmation | Done | `test_stock_taken_between_confirm_and_execute`, `test_outreach_needs_confirmation_and_respects_withdrawal` |
| Capture disabled during playback for confirmation | Done in UI (playback stopped, confirm audio never sent to the agent) | `onChunk`, `holdStart` |
| Quantity model and the four-unit example | Done | `test_spec_section_05_example` |
| Holds / donor promises / unverified externals not counted | Done | same test, `test_outreach_needs_confirmation…` |
| At coverage: cancel pending actions and invitations; late acceptance cancelled respectfully | Done | `test_coverage_cancels_open_invitations_and_late_acceptance` |
| Request, unit and appointment states | Done (CHECK constraints) | `app/db.py` |
| Immutable audit | Done (triggers block UPDATE/DELETE) | `test_audit_log_is_append_only` |
| Donor radius bands 5/15/30/50/100, batches ≤5, response window, stop on coverage/withdrawal | Done | `TestDonors`, `monitor_tick` |
| Donors ≠ units | Done (wording in results; no coverage from donors) | |
| Escalate urgent gaps immediately | Done (monitor, 180 min before deadline) | `test_escalation_near_deadline` |
| Inventory exclusions: stale, expired, recalled, quarantined, lapsed licence, safety stock | Done | `test_inventory_exceptions` |
| Component-specific compatibility; no AI substitution | Done (exact group unless staff allow alternatives) | `rules.supply_groups` |
| Crossmatch failure, recall, consent withdrawal, duplicate external | Done | tests above |
| Access isolation, concurrent reservations | Done | `test_access_isolation`, `test_concurrent_reservations_for_the_same_unit` |
| API: POST /tool, /voice, /confirm/{aid}, /demo/verify/{rid}, /demo/external/{rid}; x-demo-token | Done | `main.py`, `tests/test_api.py` |
| Live + ADK integrated runner (spec's Phase 2) | Done: ADK `Runner.run_live` drives the browser call; **not run** against Gemini here | `main.py /ws/{call_id}` |
| Noise fixtures PCM16 mono 16 kHz at 20/10/5/0/−5 dB; evaluation and metrics | Fixtures done and SNR checked; Gemini evaluation **not run** | `noise_test.py` |
| Interruption (barge-in) | Uses Gemini Live's own `interrupted` events; UI stops playback | not run |

## Known gaps (be honest about these in the demo)

- **Not run against Gemini in this build.** Live voice, ADK tool calling, the confirmation transcriber and the noise evaluation all need your API key. The model IDs in `.env.example` must be checked against what your key or project can use.
- **SQLite instead of PostgreSQL + PostGIS**, an in-process monitor instead of Pub/Sub, and an outbox table that nothing reads yet. No Cloud Run deploy and no Gemini Enterprise registration.
- **One demo user, with a demo token.** There is no real identity, roles or login.
- **Transcription is not speaker authentication.** A bystander who repeats the phrase would be accepted. Production needs trusted capture, speaker or device binding, replay/echo resistance and a human fallback.
- **Facility approval is simulated** (auto-approved and logged in the audit). No real reservations, donor messages or transport.
- **Eligibility rules are placeholders** (`ELIGIBILITY_RULES` version `demo-v1-placeholder`). They must be replaced with current national guidance reviewed by qualified staff.
- **Synthetic data only. Do not use it for patients.**
