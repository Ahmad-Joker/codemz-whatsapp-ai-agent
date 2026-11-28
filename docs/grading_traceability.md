# Grading traceability (official rubric, 100 pts)

Status legend: **Verified** means an automated test passes or a manual run was observed. **Pending human**
means it needs the student's API key, phone or recording.

| # | Category (pts) | Implementation | Evidence | Status |
|---|---|---|---|---|
| 1 | Multi-tool calling in one turn (25) | `agent.py` `ShoppingAgent._run_turn`: manual function-calling loop, parallel and sequential calls, `MAX_TOOL_ITERATIONS` bound, partial-failure summary | `test_agent.py::test_compound_arabic_message_executes_full_pipeline_in_one_turn` (5 calls, 4 Gemini rounds, one `handle_message`), `test_tool_loop_is_bounded`, `test_duplicate_mutating_call_in_same_turn_is_suppressed`, `test_model_failure_after_mutation_reports_real_partial_state` | **Verified live on WhatsApp (2026-11-28):** one Arabic message → 5 tool calls in 4 Gemini rounds → order #1, 139.98, stock 12→11 / 25→24. Also `tests/test_live_gemini.py` passed live |
| 2 | Backend integration & data correctness (20) | `tools.py` (10 HTTP tools), `backend/main.py` atomic checkout, cancel-once, ownership checks, `database.py` WAL + migration | `test_backend.py` (15 tests incl. 8-way concurrent checkout, concurrent cancel, rollback), `test_tools.py` (25 tests) | Verified |
| 3 | Live WhatsApp / Neonize (20) | `bot.py`: `NewClient`, QR to terminal + PNG, `MessageEv` routing, LID/phone identity, dedupe, own/group filter, typing indicator, send retry, reconnect/backoff, logout handling | `test_bot.py` (13 tests on real Neonize protobufs). Smoke run on 2026-11-22: real connection to WhatsApp, QR event received, PNG written | **Verified live (2026-11-28):** QR paired from a phone, message received, reply delivered, allow-list enforced |
| 4 | Governance & edge cases (15) | System prompt rules, identity injection, grounding check + rewrite, language detection, structured `error_type`s | `test_out_of_stock_item_blocks_checkout`, `test_model_cannot_choose_another_customer_identity`, `test_cannot_cancel_or_track_someone_elses_order_through_agent`, `test_invented_price_triggers_rewrite_from_tool_data`, `test_backend_outage_is_passed_to_model_as_unavailable`, Arabic/English tests | Verified (scripted). Prompt-level behaviour to be confirmed live |
| 5 | Code quality & architecture (10) | 4 separated layers, `config.py` + dotenv, type hints and docstrings on all tools, structured logging, no secrets in code | `test_all_ten_tools_have_type_hints_and_docstrings`, repo layout matches PDF §6 | Verified |
| 6 | Documentation & simulator (10) | `README.md` (20 sections), `simulate_chat.py` (interactive + `-m` scripted, `--show-tools`, `/customer` switch), `docs/demo_script.md` | Simulator config-error path run (exit 2 without key). Full chat pending the key | Partially verified |

## Acceptance gate (master prompt §19)

| Item | Status / evidence |
|---|---|
| Official CodeMZ starter backend incorporated | Verified. Downloaded from the PDF's Drive link (`backend.zip`). Original files are the base and changes are listed in README §6 |
| FastAPI server runs | Verified (baseline run of the unmodified backend + test server) |
| SQLite stores real data | Verified |
| All ten tools implemented / call real APIs | Verified (`test_tools.py`) |
| Gemini 2.5 integrated, v1beta configured | Verified live (gemini-2.5-flash over v1beta) |
| Genuine multi-tool calling / compound message in one turn | Verified live (WhatsApp + live tests) |
| Arabic + English | Verified live (Arabic order on WhatsApp; English live tests) |
| Customer sessions isolated | Verified (`test_sessions_are_isolated_per_phone`, `test_two_whatsapp_customers_get_separate_carts_end_to_end`) |
| Checkout creates orders, inventory updated, cancellation restores once | Verified |
| Empty cart / unavailable stock handled | Verified |
| Neonize integration implemented | Verified (tests + QR smoke run) |
| Live WhatsApp operation | Verified 2026-11-28: paired by QR, compound order placed from a second phone |
| Terminal simulator works | Startup and error paths verified. **Conversation pending key** |
| Automated tests pass | Verified: `74 passed, 3 skipped` |
| README, .env.example, no secrets committed | Verified (see `docs/progress.md` for the git check) |
| GitHub repository prepared | Verified: public at https://github.com/Ahmad-Joker/codemz-whatsapp-ai-agent |
| Video demonstration | Recorded and edited (4:27): https://drive.google.com/file/d/1qGbh9b9zrWO3bXff6mqkOq9-tVVT6ClO/view?usp=sharing (anyone with the link) |

## Estimated score (honest)

| Category | Max | Estimate now | After live checks + video |
|---|---:|---:|---:|
| Multi-tool | 25 | 20–23 (not yet seen with real Gemini) | 24–25 |
| Backend & data | 20 | 19–20 | 19–20 |
| WhatsApp | 20 | 10–14 (code only, no live session) | 18–20 |
| Governance | 15 | 12–14 | 13–15 |
| Code quality | 10 | 9–10 | 9–10 |
| Docs & simulator | 10 | 8–9 | 9–10 |
| **Total** | **100** | **≈88–95 (live WhatsApp verified)** | **≈92–100 with video** |
