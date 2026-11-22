"""OPTIONAL live tests against the real Gemini API (costs a few requests).

Run with::

    RUN_LIVE_GEMINI=1 pytest tests/test_live_gemini.py -v      (bash)
    $env:RUN_LIVE_GEMINI=1; pytest tests/test_live_gemini.py -v (PowerShell)

The key is read from ``.env`` (GEMINI_API_KEY). The backend is the test backend
on a temporary database, so the real store data is untouched.
"""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
import requests
from dotenv import dotenv_values

from config import PROJECT_ROOT, settings
from conftest import KEYBOARD, MOUSE, SPEAKER, product

_KEY = dotenv_values(PROJECT_ROOT / ".env").get("GEMINI_API_KEY") or os.environ.get("LIVE_GEMINI_API_KEY", "")

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GEMINI") != "1" or not _KEY,
    reason="live Gemini tests disabled (set RUN_LIVE_GEMINI=1 and GEMINI_API_KEY in .env)",
)

ARABIC_COMPOUND = ("مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، "
                   "وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.")


@pytest.fixture()
def live_agent(api):
    from agent import ShoppingAgent

    cfg = replace(settings, gemini_api_key=_KEY)
    return ShoppingAgent(cfg=cfg)


def test_live_arabic_compound_message_single_turn(api, live_agent):
    reply = live_agent.handle_message("201001234567", ARABIC_COMPOUND, phone="201001234567")
    print("\nTOOLS:", [(c.name, c.args, c.success) for c in reply.tool_calls])
    print("REPLY:", reply.text)
    names = [c.name for c in reply.tool_calls if c.success]
    assert names.count("add_item_to_cart") == 2
    assert "checkout_cart" in names
    order = next(c.result["order"] for c in reply.tool_calls if c.name == "checkout_cart" and c.success)
    assert {i["product_id"] for i in order["items"]} == {KEYBOARD, MOUSE}
    assert order["total_price"] == 139.98
    assert product(api, KEYBOARD)["stock"] == 11 and product(api, MOUSE)["stock"] == 24
    assert str(order["id"]) in reply.text
    assert any("؀" <= ch <= "ۿ" for ch in reply.text)  # answered in Arabic
    assert reply.ungrounded == []


def test_live_english_out_of_stock_does_not_checkout(api, live_agent):
    reply = live_agent.handle_message(
        "en_live", "Please add the waterproof bluetooth speaker to my cart and checkout to Nasr City, Cairo.")
    print("\nTOOLS:", [(c.name, c.args, c.success) for c in reply.tool_calls])
    print("REPLY:", reply.text)
    assert not any(c.name == "checkout_cart" and c.success for c in reply.tool_calls)
    assert requests.get(f"{api}/orders").json() == []
    assert product(api, SPEAKER)["stock"] == 0
    assert not any("؀" <= ch <= "ۿ" for ch in reply.text)  # answered in English


def test_live_checkout_without_address_asks_for_it(api, live_agent):
    reply = live_agent.handle_message("noaddr", "Add one gaming mouse to my cart and check out.")
    print("\nTOOLS:", [(c.name, c.args, c.success) for c in reply.tool_calls])
    print("REPLY:", reply.text)
    assert not any(c.name == "checkout_cart" and c.success for c in reply.tool_calls)
    # The other requested step is done now, not merely promised.
    assert any(c.name == "add_item_to_cart" and c.success for c in reply.tool_calls)
    assert "address" in reply.text.lower()  # English message -> English reply asking for the address
