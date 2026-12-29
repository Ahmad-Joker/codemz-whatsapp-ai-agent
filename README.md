# Autonomous WhatsApp AI Agent for E-Commerce (Multi-Tool Calling)

**CodeMZ Internships 2026 · AI Agents Development with Python · Final capstone**

Customers chat on WhatsApp in Arabic or English and the agent does the shopping for them. It searches
the catalog, checks stock, fills the cart, checks out, tracks orders and cancels them. One message can
contain several requests, and the agent runs all of them in the same turn. Every price, stock level and
order number in a reply comes from the original CodeMZ FastAPI + SQLite backend. The agent never makes
them up.

> مثال: *"مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي."*
> → 2 searches → 2 add-to-cart (each returns the updated cart) → checkout → one reply with the real order number and total. 4 Gemini requests in total.

## 🎬 Demo video

**[Watch the 4½-minute demo on Google Drive](https://drive.google.com/file/d/1qGbh9b9zrWO3bXff6mqkOq9-tVVT6ClO/view?usp=sharing)**

It shows the FastAPI backend, the bot connected to live WhatsApp, and one Arabic message running five
tool calls in a single turn (order #1, 139.98 EGP). Stock drops in the database from 12 to 11 and from
25 to 24. It also shows an out-of-stock request handled without placing an order, and the test suite.

**Reviewers:** see [REVIEWER_NOTES.md](REVIEWER_NOTES.md) for the short run-and-test guide.

---

## 1. Architecture

```
 WhatsApp user ──► INGRESS  bot.py (Neonize / whatsmeow)
                    • QR pairing, receive/send, reconnect
                    • ignore own/group/duplicate msgs
                    • identity = authenticated sender phone
                         │ customer_id, text
                         ▼
                   REASONER  agent.py (Gemini 2.5, google-genai, api_version=v1beta)
                    • customer_sessions[phone] → own memory + lock
                    • manual function-calling loop (≤ MAX_TOOL_ITERATIONS)
                    • injects customer identity into every tool call
                    • duplicate-mutation guard, grounding (anti-hallucination) check
                         │ function calls          ▲ function responses (JSON)
                         ▼                         │
                   TOOLS  tools.py — 10 typed, documented functions → HTTP (requests)
                         │
                         ▼
                   BACKEND  backend/ (original CodeMZ FastAPI + SQLAlchemy + SQLite)
                    • atomic checkout (no overselling), stock restored once on cancel
```

`simulate_chat.py` drives the **same** `ShoppingAgent` from the keyboard instead of WhatsApp.

## 2. Technology stack

| Layer | Technology |
|---|---|
| Ingress | [Neonize](https://github.com/krypton-byte/neonize) 0.12 (Python binding of whatsmeow), segno (QR) |
| Reasoner | Gemini 2.5 Flash via the official **Google GenAI SDK** (`google-genai`), `api_version="v1beta"` |
| Tools | Python 3.10+, `requests`, type hints + docstrings |
| Backend | FastAPI, SQLAlchemy 2, SQLite, Pydantic v2 (the supplied CodeMZ starter backend) |
| Config | `python-dotenv` (`config.py` is the single source of settings) |
| Tests | pytest: real backend on a temporary DB, scripted Gemini stand-in, real Neonize protobufs |

## 3. Repository layout

```
ecommerce-whatsapp-agent/
├── backend/               # original CodeMZ starter backend (extended, see §6)
│   ├── main.py            # REST endpoints: categories, products, cart, checkout, orders
│   ├── models.py          # SQLAlchemy tables
│   ├── database.py        # engine/session (+ WAL, busy timeout, light migration)
│   ├── schemas.py         # Pydantic request/response models
│   └── seed_data.py       # 3 categories + 7 products  (ecommerce.db is generated, not committed)
├── config.py              # all settings from .env
├── tools.py               # the 10 tools
├── agent.py               # Gemini agent + customer_sessions
├── bot.py                 # live WhatsApp bot (Neonize)
├── simulate_chat.py       # terminal simulator
├── tests/                 # 74 automated tests (+3 optional live Gemini tests)
├── docs/                  # progress log, grading traceability, demo script
├── requirements.txt
├── .env.example
└── .gitignore
```

## 4. Prerequisites

* Python **3.10+** (developed and tested on 3.13, Windows 11)
* A Gemini API key from <https://aistudio.google.com/apikey>
* A WhatsApp account on a phone for the bot. Use a test or secondary number, plus one or more test contacts who have agreed to take part.
* Windows, macOS or Linux (Neonize ships prebuilt binaries for all three)

## 5. Installation

```powershell
git clone <your-repo-url> ecommerce-whatsapp-agent
cd ecommerce-whatsapp-agent
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env              # macOS/Linux: cp .env.example .env
```

Open `.env` and set `GEMINI_API_KEY=...`. All variables are documented in `.env.example`:

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | (required) | Google AI Studio key |
| `GEMINI_MODEL` | `gemini-2.5-flash` | any Gemini 2.5 model that supports function calling |
| `GEMINI_API_VERSION` | `v1beta` | required by the CodeMZ spec |
| `MAX_TOOL_ITERATIONS` | `12` | safety bound on model↔tool round trips per message |
| `MAX_HISTORY_TURNS` | `20` | turns remembered per customer |
| `BACKEND_URL` | `http://127.0.0.1:8000` | FastAPI address |
| `ALLOWED_NUMBERS` | empty (everyone) | comma-separated phone allow-list (digits, e.g. `201001234567`) |
| `WHATSAPP_SESSION_DB` | `whatsapp_session.sqlite3` | WhatsApp login store (private) |

> **Windows note:** if `python -m venv` fails with `ensurepip ... returned non-zero exit status`, the
> project path is probably too long for Windows' 260-character limit. Clone the project into a short path
> such as `C:\dev\ecommerce-whatsapp-agent`, or create the venv somewhere short such as `C:\venvs\codemz`.

## 6. Backend setup (original starter backend)

The `backend/` folder is the backend CodeMZ supplied
([official archive](https://drive.google.com/file/d/1skKVcIeQBV9izv9IkNTa1QYHQmhRI2gW/view)). Every
original route and behaviour is kept. These are the extensions:

| Change | Why |
|---|---|
| `orders.shipping_address`, `orders.created_at` (+ `ensure_schema()` migration for old DBs) | The original checkout silently dropped the delivery address |
| Checkout reserves stock with `UPDATE … WHERE stock >= qty` inside one transaction | The original read-then-subtract code could oversell when two customers checked out at the same time. A failed checkout now rolls back completely |
| Cancel uses compare-and-set on status. Only `pending`/`processing` orders can be cancelled, and a cancelled order can't be re-activated | Stock is restored exactly once, even with simultaneous cancel requests |
| Optional `customer_name` query parameter on `GET /orders/{id}`, `PUT /orders/{id}/cancel`, `DELETE /cart/items/{id}` returns **403** for other customers' records | Ownership checks. The agent always sends it |
| `GET /health`, env-configurable DB path (`ECOMMERCE_DB_PATH`), SQLite WAL + busy timeout | Operations and isolated tests |
| `seed_data.py --reset` | Fresh demo state |

### Initialize the database

```powershell
cd backend
python seed_data.py            # creates backend/ecommerce.db with 3 categories + 7 products
python seed_data.py --reset    # wipe orders/carts and restore original stock
```

### Run FastAPI

```powershell
cd backend
uvicorn main:app --port 8000
```

Swagger UI: <http://127.0.0.1:8000/docs>. Leave this terminal running.

## 7. Terminal simulator (no phone needed)

In a second terminal at the project root, with the venv activated:

```powershell
python simulate_chat.py --show-tools
```

```
Customer ID: test_customer_001
You: Show me gaming keyboards
   [1] OK  search_products({"keyword": "gaming keyboard"}) -> {...}
Agent: ...
```

* `--customer 201001234567` lets you chat as a different number
* `--show-tools` prints every tool call and its backend result
* `-m "message"` sends a message non-interactively (repeat the flag for a scripted conversation)
* In-chat commands: `/reset` clears memory, `/tools` toggles the trace, `/customer <id>` switches customer (useful to show session isolation), `/exit` quits

## 8. WhatsApp bot

```powershell
python bot.py
```

### QR authentication

1. On first start the terminal prints a QR code and also saves it as `whatsapp_qr.png`.
2. On the bot's phone, open **WhatsApp → Settings → Linked devices → Link a device** and scan the code.
   The code refreshes about every 20 seconds, and a new one is printed automatically.
3. When the terminal shows `✅ WhatsApp connected`, send a message to that number from another phone.
4. The login is saved in `whatsapp_session.sqlite3`, so later starts reconnect without a QR. To pair a
   different account, delete that file and restart.

What the bot does with each message:
* It ignores its own messages, groups (unless `REPLY_IN_GROUPS=true`), status broadcasts, empty or media-only messages, redelivered duplicates (by message ID) and backlog messages older than 15 minutes.
* The customer ID is the sender's phone number taken from the WhatsApp JID. For privacy-LID senders it uses `SenderAlt`, and falls back to a stable `lid_<id>`. Gemini never chooses the identity, so one customer can't reach another customer's cart or orders.
* Messages are processed on a worker pool. Each customer's messages are serialized, and different customers run in parallel. A "typing…" indicator shows while the agent works.
* whatsmeow reconnects automatically. Connection errors are retried with backoff, and a logout tells you to re-pair.

## 9. The ten tools (`tools.py`)

| # | Tool | Endpoint | Purpose |
|---|---|---|---|
| 1 | `list_categories()` | `GET /categories` | All categories |
| 2 | `search_products(keyword, category_id, in_stock_only)` | `GET /products` | Search by name and category. Falls back to per-word search, so "gaming keyboard" still finds keyboards |
| 3 | `get_product_details(product_id)` | `GET /products/{id}` | Price, description, live stock |
| 4 | `get_customer_cart(customer_name)` | `GET /cart/{name}` | Lines, subtotals, total |
| 5 | `add_item_to_cart(customer_name, product_id, quantity=1)` | `POST /cart/items` | Validates the product and stock before changing anything |
| 6 | `remove_cart_item(item_id)` | `DELETE /cart/items/{id}` | Ownership-checked |
| 7 | `clear_customer_cart(customer_name)` | `DELETE /cart/{name}` | Empty the cart |
| 8 | `checkout_cart(customer_name, shipping_address)` | `POST /orders/checkout` | Refuses to run without an address. Deducts real stock and returns the order |
| 9 | `track_order(order_id)` | `GET /orders/{id}` | Status, items, address. Ownership-checked |
| 10 | `cancel_order(order_id)` | `PUT /orders/{id}/cancel` | Restores stock once. Ownership-checked |

Every tool returns `{"success": true, ...}` or
`{"success": false, "error": "...", "error_type": "not_found|validation|insufficient_stock|empty_cart|forbidden|backend_unavailable|backend_error"}`.
The PDF writes the paths with a trailing slash (`/categories/`). The starter backend declares them
without one, so the tools call the real routes directly. The slash versions still work through a 307 redirect.

## 10. Multi-tool calling walkthrough

`ShoppingAgent.handle_message()` runs one turn:

1. It loads `customer_sessions[phone]` (history plus a lock) and appends the user text.
2. It calls `client.models.generate_content(...)` with the 10 function declarations. The SDK's automatic calling is disabled, so the agent controls the loop.
3. If Gemini returns function calls (one or several in parallel), each one runs through `ToolExecutor`. The executor drops any unknown arguments and injects the authenticated `customer_name`. All the results go back to Gemini in a single message.
4. Steps 2–3 repeat until Gemini answers in text, or until `MAX_TOOL_ITERATIONS` is reached. In that case the agent sends an explicit partial-result message that lists what actually changed.
5. **Grounding check:** decimal amounts and order numbers in the draft reply are compared with every number that appeared in a tool call or result. If any are unverified, the model is asked once to rewrite the reply from tool data. The rejected draft is not saved to memory.
6. **Duplicate guard:** if Gemini repeats an identical state-changing call in the same turn, it isn't executed a second time.

Tool trace of the PDF scenario (from `tests/test_agent.py::test_compound_arabic_message_executes_full_pipeline_in_one_turn`):

```
round 1  search_products(keyword="mechanical keyboard") + search_products(keyword="gaming mouse")
round 2  add_item_to_cart(product_id=1) + add_item_to_cart(product_id=2)     ← ids taken from round 1
         (each add result also returns the whole cart, so no separate get_customer_cart round)
round 3  checkout_cart(shipping_address="القاهرة - المعادي")
round 4  final reply: order #N, total 139.98, address — all from the checkout result
```

Governance in the system prompt: the agent answers in the customer's language and uses WhatsApp
`*bold*`. It translates product words to English for search. It never checks out without an explicit
request and an address. It checks the cart contents (returned by each add) before checkout, and if any requested item failed it doesn't
check out and asks the customer instead. It never invents prices, stock, order numbers, discounts or
delivery dates.

## 11. Example messages

| Arabic | English |
|---|---|
| مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي. | Do you have noise cancelling headphones? How much are they? |
| عندكم إيه في قسم الصوتيات؟ | Add 2 USB-C cables and the laptop stand, then show my cart. |
| ضيفلي السماعة البلوتوث المقاومة للمياه | Remove the cable from my cart. |
| فين طلبي رقم 1؟ | Cancel order 1. |
| فضّي السلة | Checkout to 12 Tahrir St, Dokki, Giza. |

## 12. Testing

```powershell
pytest -q                       # 74 passed, 3 skipped
```

* The **real** FastAPI app runs in a background thread on a temporary SQLite file. The submission database is never touched.
* `test_backend.py` covers inventory maths, rollback on failed checkout, cancel-once (including 8 concurrent cancels), 8 concurrent checkouts racing for 4 monitors (exactly 4 succeed), 403 ownership checks, 404s, and the schema migration.
* `test_tools.py` covers all 10 tools plus their failure modes, including the backend being down.
* `test_agent.py` covers the compound Arabic message in one turn, English, out-of-stock, identity spoofing, session isolation, duplicate-mutation suppression, the loop bound, model failure after a mutation, hallucination detection and rewrite, and the v1beta configuration.
* `test_bot.py` builds real Neonize `MessageEv` protobufs to test text extraction, phone/LID identity, own/group/old/duplicate filtering, the allow-list, retries, and two phones getting separate carts end to end.
* Gemini is replaced by a scripted stand-in that reads the real function responses, so dependent calls are genuinely tested.

**Optional live tests against the real Gemini API** (makes a few API calls):

```powershell
$env:RUN_LIVE_GEMINI="1"; pytest tests/test_live_gemini.py -v -s
```

## 13. Security considerations

* Secrets live only in `.env`, which git ignores. `.env.example` has placeholders only.
* The WhatsApp session store and QR images are git-ignored. Treat `whatsapp_session.sqlite3` like a password, because anyone holding it can act as the linked device.
* Customer identity comes from WhatsApp's authenticated sender, never from message text or the model. Cart, order-tracking and cancel calls are ownership-checked by the backend (403).
* Phone numbers are masked in logs, and shipping addresses are not logged.
* Tools validate input (positive integers, address length, no `/` in identifiers) and use HTTP timeouts. Backend errors become structured results and are never shown as success.
* The agent never accesses SQLite directly. All changes go through the backend API.
* `ALLOWED_NUMBERS` limits a demo to approved test contacts.
* The starter backend has **no authentication** (by design of the assignment). Run it on `127.0.0.1` and don't expose port 8000 publicly.

## 14. Troubleshooting

| Problem | Fix |
|---|---|
| `GEMINI_API_KEY is not set` | Create `.env` from `.env.example` and add the key |
| `backend not reachable` | Start `uvicorn main:app --port 8000` inside `backend/` |
| `404 models/... not found` | The model name in `GEMINI_MODEL` isn't available to your key. Try `gemini-2.5-flash` or `gemini-2.5-pro` |
| `429 RESOURCE_EXHAUSTED` | Free-tier quota reached. Wait, or use another key. The agent retries 429/5xx twice |
| QR not scanning | Open `whatsapp_qr.png` and zoom in, or enlarge the terminal. Codes expire after about 20 s |
| Bot stops answering after a phone logout | Delete `whatsapp_session.sqlite3` and restart to re-pair |
| `StreamReplaced` in logs | Another `bot.py` instance is running with the same session. Stop one |
| Arabic shows as `???` in the terminal | Use Windows Terminal, or run `chcp 65001` |
| Want a clean demo | `cd backend && python seed_data.py --reset` |

## 15. Known limitations

* No payment step. Checkout creates a `pending` order, as the starter backend does.
* The cart doesn't reserve stock. Availability is guaranteed only at checkout (atomically).
* Product search matches English product names. The agent translates Arabic requests into English keywords.
* Conversation memory is in-process and is lost when `bot.py` restarts. Carts and orders live in SQLite and survive restarts.
* The grounding check covers decimal prices and order numbers. Other wording relies on the system prompt.
* WhatsApp linked-device automation is unofficial (whatsmeow). Use a test number, keep the message volume low and only message contacts who agreed.

---

Docs: [`docs/progress.md`](docs/progress.md) · [`docs/grading_traceability.md`](docs/grading_traceability.md) · [`docs/demo_script.md`](docs/demo_script.md)
