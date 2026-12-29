# Reviewer notes — how to run and test

Short guide for the CodeMZ reviewer. Full details are in [README.md](README.md); grading evidence is in
[docs/grading_traceability.md](docs/grading_traceability.md).

**Demo video (4:27):** https://drive.google.com/file/d/1qGbh9b9zrWO3bXff6mqkOq9-tVVT6ClO/view?usp=sharing

## 1. Quick start (Python 3.10+)

```powershell
git clone https://github.com/Ahmad-Joker/codemz-whatsapp-ai-agent.git
cd codemz-whatsapp-ai-agent
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # macOS/Linux: cp .env.example .env
```

Open `.env` and set `GEMINI_API_KEY=...` (from https://aistudio.google.com/apikey).

Start the original CodeMZ backend and keep this terminal open:

```powershell
cd backend
python seed_data.py
uvicorn main:app --port 8000
```

Swagger UI: http://127.0.0.1:8000/docs

## 2. Test without WhatsApp (terminal simulator)

The simulator uses the same agent, the same 10 tools and the same backend as the WhatsApp bot.
In a second terminal at the project root:

```powershell
python simulate_chat.py --show-tools
```

`--show-tools` prints every tool call and the real backend result.

Multi-tool message (one turn: search ×2 → add ×2 → checkout):

> مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.

Edge cases worth trying:

| Message | Expected |
|---|---|
| `Add the waterproof bluetooth speaker and checkout to Nasr City` | Out of stock (0), **no order** is placed |
| `checkout to Giza` (with an empty cart) | Says the cart is empty, no order |
| `track order 999` | Order not found |
| `Add one gaming mouse and check out` | Mouse is added, then asks for the shipping address |

In-chat commands: `/customer <id>` switches customer (shows session isolation), `/reset` clears memory,
`/tools` toggles the trace, `/exit` quits.

## 3. Automated tests (no API key or phone needed)

```powershell
pytest -q
```

Expected: **80 passed, 3 skipped**. The tests run the real FastAPI + SQLite backend on a temporary
database (the real `ecommerce.db` is never touched) and cover all 10 tools, multi-tool turns,
oversell protection with concurrent checkouts, cancel-restores-stock-once, session isolation and the
hallucination check.

The 3 skipped tests call the real Gemini API and are off by default:

```powershell
$env:RUN_LIVE_GEMINI="1"; pytest tests/test_live_gemini.py -v -s
```

## 4. Live WhatsApp (Neonize)

```powershell
python bot.py
```

1. Scan the QR code: WhatsApp → **Linked devices** → **Link a device**.
2. Set `ALLOWED_NUMBERS` in `.env` so the bot only replies to your test number.
3. Message the linked number from **another** phone (the bot ignores its own messages).

## Notes

- Reset the store data any time: `cd backend && python seed_data.py --reset`
- Gemini free tier is about 20 requests/day; one compound order uses about 4. A `429` means the quota
  is used up: wait for the reset or use a billed key.
- New WhatsApp accounts are sometimes temporarily blocked from linking devices ("can't link new
  devices"). Use an older account as the bot.
- No secrets are in the repository: `.env`, the database and the WhatsApp session are git-ignored.
