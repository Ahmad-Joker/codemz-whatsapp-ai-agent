# Progress log

## 2026-11-22: Session 1

### Done
- **Audit:** read the Arabic spec PDF (5 pages: rubric, 10 tools, v1beta requirement, repo layout).
  Downloaded the official `backend.zip` from the PDF's Google Drive link (5 files: main, models,
  database, schemas, seed_data).
- **Baseline of the unmodified backend:** all routes respond. Checkout deducts stock and cancel restores
  it. Trailing-slash URLs 307-redirect correctly. Problems found:
  1. `shipping_address` was silently dropped (not in the schema or model).
  2. Checkout read the stock and then subtracted it, so concurrent checkouts could oversell.
  3. No ownership checks on cancel, remove-item or track.
  4. A cancelled order could be set back to pending without deducting stock again.
- **Backend extensions** (README §6) fix all four. Original routes are kept.
- **Implemented** `config.py`, `tools.py` (10 tools), `agent.py` (Gemini loop, sessions, grounding),
  `bot.py` (Neonize), `simulate_chat.py`.
- **Tests:** `pytest -q` gives **74 passed, 3 skipped** (the skipped ones are the opt-in live Gemini tests).
- **Neonize smoke run:** the real client connected to WhatsApp, a QR event was received and the PNG was
  written (not paired, nobody scanned it).
- Seeded the submission DB (`backend/ecommerce.db`, git-ignored).
- Docs: README, demo script, grading traceability.

### Environment notes
- Python 3.13.0, google-genai 3.6.1, neonize 0.12.4, fastapi 0.165, SQLAlchemy 2.1.9, pydantic 2.14.
- The venv was created at `C:\Users\ahmad\.venvs\codemz-agent` because the session folder path is
  longer than Windows' 260-character limit, which makes `ensurepip` fail.

### Blocked on human action
1. `GEMINI_API_KEY` in `.env`, then run:
   `python simulate_chat.py --show-tools -m "<Arabic compound message>"` and
   `$env:RUN_LIVE_GEMINI="1"; pytest tests/test_live_gemini.py -v -s`
2. Scan the WhatsApp QR (`python bot.py`) and send a test message from a second phone.
3. Record the 3–5 minute video (`docs/demo_script.md`).
4. Create the GitHub repo and push.

### Continuation plan (if a new session picks this up)
1. With the key present, run the live tests. If Gemini skips steps or asks unnecessary questions, tune
   `SYSTEM_INSTRUCTION` in `agent.py` and re-run them.
2. Run the simulator through the README §11 examples and fix any behaviour gaps.
3. Do the live WhatsApp check, then update `docs/grading_traceability.md` statuses.

## 2026-11-22/23: Session 2 (live verification)

### Verified live
- The Gemini key works over v1beta. The PDF's Arabic compound message passed live: 6 tool calls in one
  turn, order #1, total 139.98, stock deducted (`tests/test_live_gemini.py`).
- English out-of-stock: no order. English checkout without an address: the item was added, then the
  address was requested.
- QR auto-restart: an unattended run produced a fresh QR every round for 4 minutes.
- Partial-failure honesty: when Gemini quota ran out mid-turn (after 5 successful tool calls), the agent
  reported exactly what was in the cart and did not claim a checkout.

### Bugs found by live testing (fixed)
- Free-tier 429s broke multi-round turns. The agent now waits for the delay Google returns.
- An English message got an Arabic reply. The reply language is now set on every turn.
- The model promised "I'll add it" without calling the tool. The prompt now requires doing every
  possible step and then asking.
- The bot sat idle after the QR expired, then exited. It now restarts pairing automatically.
- The bot tests read the developer's `.env` allow-list. They are now isolated.

### External limits (not code)
- Gemini free tier: **20 requests/day** and 5/minute for gemini-2.5-flash. One compound order is about
  5 requests. gemini-2.5-flash-lite and gemini-2.5-pro return 404 for new users, so 2.5-flash is the
  only Gemini 2.5 option. The quota resets at midnight Pacific time.
- WhatsApp returned "can't link new devices right now" on the student's account (a temporary
  server-side restriction). Retry later, and only once.
- The real DB has a leftover test cart for customer 201000000099. Run `python seed_data.py --reset`
  before recording.

## 2026-11-28: Session 3 (live WhatsApp)

- The project moved to `Downloads/codemz/ecommerce-whatsapp-agent`. `.git` and `.env` had to be copied
  by hand because the app never copies them.
- Both of the student's own WhatsApp accounts refused to link ("can't link new devices right now"),
  probably because they are new. Another phone's account was used as the store, and the student's
  number (allow-listed) acted as the customer.
- **Live result:** the PDF's Arabic compound message on real WhatsApp produced search x2, add x2 and
  checkout in **4 Gemini rounds**, a reply in about 6 seconds, order #1 for 139.98 to "القاهرة - المعادي",
  and stock going 12->11 and 25->24.
- Fixed: customer phone numbers appeared unmasked in the tools' log lines.
- Remaining: record the video (`docs/demo_script.md`, run `seed_data.py --reset` first), push to
  GitHub, submit.

- Demo video recorded and edited to 4:27 (`Downloads/codemz/videos/CodeMZ_WhatsApp_Agent_Demo.mp4`, not in git).
- Pushed to https://github.com/Ahmad-Joker/codemz-whatsapp-ai-agent (public).
