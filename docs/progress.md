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
