# Demo video script (3–5 minutes)

The PDF requires a screen recording that shows the backend running, the QR scan, a compound
(multi-tool) WhatsApp message, and the database update. Everything shown must be real.

## Before you hit record (checklist)

- [ ] `.env` has a working `GEMINI_API_KEY`. Check it with `python simulate_chat.py -m "hi"`.
- [ ] Fresh data: `cd backend && python seed_data.py --reset`
- [ ] For a fresh QR on camera, delete `whatsapp_session.sqlite3`. Or keep it and say "already paired" and show *Linked devices* on the phone.
- [ ] Set `ALLOWED_NUMBERS=<your test contact number>` in `.env`.
- [ ] 3 terminals open at the project root: **T1** backend, **T2** bot, **T3** spare for DB checks.
- [ ] Browser tab at `http://127.0.0.1:8000/docs`.
- [ ] Phone mirrored to the PC (Windows *Phone Link*, or `scrcpy`), or film the phone next to the screen.
- [ ] Recorder: **Win+Alt+R** (Xbox Game Bar) or OBS Studio, with microphone on.
- [ ] Terminal font ≥ 16 pt, and notifications off.

Commands for T3:

```powershell
# stock of keyboard (1) and mouse (2)
curl.exe -s http://127.0.0.1:8000/products/1 ; curl.exe -s http://127.0.0.1:8000/products/2
# all orders
curl.exe -s http://127.0.0.1:8000/orders
```

## Scenes and narration

### Scene 1 — Introduction (≈30 s)
**Screen:** README architecture diagram.
**Say:** "This is my CodeMZ capstone: an autonomous WhatsApp shopping agent. It has four layers. Neonize
receives WhatsApp messages. Gemini 2.5 reasons and calls tools. Ten Python tools call the original CodeMZ
FastAPI backend, and SQLite stores the real inventory and orders."

### Scene 2 — Backend (≈40 s)
**T1:** `cd backend` → `uvicorn main:app --port 8000`
**Browser:** `/docs` → `GET /products` → *Try it out* → Execute. Point at the Mechanical Keyboard row: price 89.99, stock 12.
**T3:** run the stock command. **Say:** "Keyboard stock is 12 and mouse stock is 25. Remember these numbers."

### Scene 3 — WhatsApp QR (≈40 s)
**T2:** `python bot.py` → the QR appears.
**Phone:** WhatsApp → Settings → Linked devices → Link a device → scan.
**T2:** shows `✅ WhatsApp connected`. **Say:** "The bot is linked as a WhatsApp device. Each phone number gets its own session and its own cart."

### Scene 4 — Multi-tool calling in one message (≈60 s)
**Test phone → bot number**, send exactly:

> مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.

**T2:** point at the log lines: `tool search_products …` ×2, `tool add_item_to_cart …` ×2, `get_customer_cart`, `checkout_cart`, then `turn … rounds=5`.
**Phone:** one Arabic reply with both products, prices, the total of 139.98 EGP, the order number and the address.
**Say:** "One message, six tool calls, executed in sequence in a single turn. The product IDs from the searches were fed into the add-to-cart calls."

### Scene 5 — Verification in the database (≈40 s)
**T3:** run the stock command again → keyboard **11**, mouse **24**. Then `curl.exe -s http://127.0.0.1:8000/orders` → the new order with `shipping_address` "القاهرة - المعادي".
**Say:** "Stock was really deducted and the order was really stored. The agent's answer matches the database."

### Scene 6 — Reliability / edge case (≈40 s)
Send from the phone:

> Add the waterproof bluetooth speaker to my cart and checkout to Nasr City

**Phone:** the agent says it is out of stock (available 0) and does **not** place an order.
Optional second case: `cancel order <N>` → status cancelled → re-run the stock command → back to 12 / 25.
**Say:** "The agent only reports what the backend confirms. Out-of-stock items, empty carts and other customers' orders are all handled safely."

### Scene 7 — Conclusion (≈20 s)
**Screen:** `pytest -q` output (74 passed).
**Say:** "Python, FastAPI, SQLite, Gemini 2.5 with v1beta function calling, and Neonize. The agent runs
multi-step shopping requests in one turn, keeps every customer isolated, and has no hallucinated data.
Thank you."

## After recording
- Trim to 3–5 minutes, export MP4 (1080p), and upload it to Google Drive or YouTube (unlisted).
- Don't commit the video (`*.mp4` is git-ignored). Put the link in the submission form and the README.
- If the phone screen showed other chats or contacts, blur them.
