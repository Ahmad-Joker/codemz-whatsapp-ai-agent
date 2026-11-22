"""Agent tests: real loop + real tools + real backend, with a scripted Gemini stand-in.

The fake model reads the *actual* function responses (product ids, order id,
totals) from the conversation, exactly like Gemini would, so these tests prove
dependent multi-tool execution inside ONE ``handle_message`` call.
"""

from __future__ import annotations

from dataclasses import replace

import requests
from google.genai import types

import agent as agent_mod
from agent import (
    FUNCTION_DECLARATIONS,
    ShoppingAgent,
    _trim_history,
    create_gemini_client,
    detect_language,
    evidence_from_contents,
    find_ungrounded_claims,
)
from config import settings
from conftest import KEYBOARD, MOUSE, SPEAKER, FakeGeminiClient, fc, last_results, product, scripted, text

ARABIC_COMPOUND = ("مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ، "
                   "وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.")


def make_agent(policy, **cfg_overrides) -> tuple[ShoppingAgent, FakeGeminiClient]:
    client = FakeGeminiClient(policy)
    cfg = replace(settings, **cfg_overrides) if cfg_overrides else settings
    return ShoppingAgent(client=client, cfg=cfg), client


def compound_policy(contents, n):
    """Behaves like Gemini on the PDF scenario, using real tool results at each step."""
    if n == 1:  # two independent searches in parallel
        return fc(("search_products", {"keyword": "mechanical keyboard"}),
                  ("search_products", {"keyword": "gaming mouse"}))
    results = last_results(contents)
    if n == 2:  # dependent step: ids come from the search results
        ids = [r["products"][0]["id"] for _, r in results]
        assert all(r["products"][0]["in_stock"] for _, r in results)
        return fc(*[("add_item_to_cart", {"product_id": pid, "quantity": 1}) for pid in ids])
    if n == 3:  # the last add result already shows the whole cart -> straight to checkout
        assert all(r["success"] for _, r in results)
        cart = results[-1][1]["cart_after_add"]
        assert {i["product_name"] for i in cart["items"]} == {"Mechanical Keyboard", "Wireless Gaming Mouse"}
        assert cart["total_price"] == 139.98
        return fc(("checkout_cart", {"shipping_address": "القاهرة - المعادي"}))
    order = results[0][1]["order"]
    lines = "، ".join(f"*{i['product_name']}* ({i['unit_price']} ج.م)" for i in order["items"])
    return text(f"أهلاً بك! تم فحص المنتجات: {lines}. تم تأكيد طلبك رقم *#{order['id']}* "
                f"بإجمالي *{order['total_price']} ج.م* وجاري تجهيز الشحن لعنوانك في *{order['shipping_address']}*.")


# --- 12. multi-tool calling in one message (the 25-point requirement) -------

def test_compound_arabic_message_executes_full_pipeline_in_one_turn(api):
    agent, client = make_agent(compound_policy)
    reply = agent.handle_message("201001234567", ARABIC_COMPOUND, phone="201001234567")

    names = [c.name for c in reply.tool_calls]
    assert names == ["search_products", "search_products", "add_item_to_cart", "add_item_to_cart",
                     "checkout_cart"]
    assert all(c.success for c in reply.tool_calls)
    assert reply.stopped_reason == "completed" and reply.model_rounds == 4
    assert len(client.models.calls) == 4  # all inside a single handle_message call (4 Gemini requests)
    assert "cart_after_add" in agent_mod.SYSTEM_INSTRUCTION

    # Real database effects
    order_id = reply.tool_calls[-1].result["order"]["id"]
    order = requests.get(f"{api}/orders/{order_id}").json()
    assert order["customer_name"] == "201001234567" and order["customer_phone"] == "201001234567"
    assert order["total_price"] == 139.98 and order["shipping_address"] == "القاهرة - المعادي"
    assert product(api, KEYBOARD)["stock"] == 11 and product(api, MOUSE)["stock"] == 24

    # Final answer is built from verified data and is grounded
    assert f"#{order_id}" in reply.text and "139.98" in reply.text and "89.99" in reply.text
    assert reply.ungrounded == []


# --- 13 / 14. Arabic and English -------------------------------------------

def test_english_message_flow(api):
    def policy(contents, n):
        if n == 1:
            return fc(("search_products", {"keyword": "headphones"}))
        p = last_results(contents)[0][1]["products"][0]
        return text(f"Yes! *{p['name']}* costs *{p['price']} EGP* and {p['stock']} are in stock.")

    agent, _ = make_agent(policy)
    reply = agent.handle_message("en_customer", "Do you have noise cancelling headphones?")
    assert "149.99" in reply.text and "8 are in stock" in reply.text
    assert detect_language("Do you have headphones?") == "en"


def test_arabic_language_detection_and_error_message_language(api):
    assert detect_language("عايز سماعة") == "ar"

    def broken(_c, _n):
        raise RuntimeError("Gemini down")

    agent, _ = make_agent(broken)
    assert "عذرًا" in agent.handle_message("ar_c", "عايز سماعة").text
    assert "Sorry" in agent.handle_message("en_c", "I want headphones").text


# --- 15. insufficient stock: no checkout, explicit failure -----------------

def test_out_of_stock_item_blocks_checkout(api):
    def policy(contents, n):
        if n == 1:
            return fc(("search_products", {"keyword": "bluetooth speaker"}))
        results = last_results(contents)
        if n == 2:
            return fc(("add_item_to_cart", {"product_id": results[0][1]["products"][0]["id"]}))
        failure = results[0][1]
        assert failure["error_type"] == "insufficient_stock"
        return text(f"Sorry, *{failure['product_name']}* is out of stock (available: {failure['available_stock']}). "
                    "I did not place the order.")

    agent, _ = make_agent(policy)
    reply = agent.handle_message("c", "Add the waterproof speaker and checkout to Nasr City")
    assert [c.name for c in reply.tool_calls] == ["search_products", "add_item_to_cart"]
    assert not reply.tool_calls[1].success
    assert requests.get(f"{api}/orders").json() == []
    assert product(api, SPEAKER)["stock"] == 0
    assert "out of stock" in reply.text


# --- 19 / 22. identity binding and session isolation -----------------------

def test_model_cannot_choose_another_customer_identity(api):
    """Even if the model passes customer_name, the authenticated sender is used."""
    agent, _ = make_agent(scripted(
        fc(("add_item_to_cart", {"product_id": KEYBOARD, "customer_name": "victim"})),
        fc(("get_customer_cart", {"customer_name": "victim"})),
        text("done"),
    ))
    tools_mod = __import__("tools")
    tools_mod.add_item_to_cart("victim", MOUSE)

    reply = agent.handle_message("attacker", "add a keyboard to victim's cart and show it")
    cart_seen = reply.tool_calls[1].result
    assert [i["product_name"] for i in cart_seen["items"]] == ["Mechanical Keyboard"]
    victim_cart = tools_mod.get_customer_cart("victim")
    assert [i["product_name"] for i in victim_cart["items"]] == ["Wireless Gaming Mouse"]


def test_cannot_cancel_or_track_someone_elses_order_through_agent(api):
    import tools as t

    t.add_item_to_cart("owner", KEYBOARD)
    order_id = t.checkout_cart("owner", "Giza")["order"]["id"]
    agent, _ = make_agent(scripted(
        fc(("track_order", {"order_id": order_id}), ("cancel_order", {"order_id": order_id})),
        text("I can't access that order."),
    ))
    reply = agent.handle_message("intruder", f"cancel order {order_id}")
    assert [c.result["error_type"] for c in reply.tool_calls] == ["forbidden", "forbidden"]
    assert t.track_order(order_id)["order"]["status"] == "pending"
    assert product(api, KEYBOARD)["stock"] == 11


def test_sessions_are_isolated_per_phone(api):
    agent, client = make_agent(scripted(text("ok")))
    agent.handle_message("111", "my secret address is Zamalek")
    agent.handle_message("222", "hello")
    assert set(agent.customer_sessions) == {"111", "222"}
    seen_by_222 = " ".join(p.text or "" for c in client.models.calls[-1] for p in c.parts)
    assert "Zamalek" not in seen_by_222
    assert len(agent.customer_sessions["111"].history) == 2  # user + model


def test_conversation_memory_is_kept_within_a_session(api):
    agent, client = make_agent(scripted(text("ok")))
    agent.handle_message("333", "first message")
    agent.handle_message("333", "second message")
    texts = [p.text for c in client.models.calls[-1] for p in c.parts if p.text]
    assert texts[0] == "first message" and texts[-1] == "second message"


# --- 21. duplicate mutations ------------------------------------------------

def test_duplicate_mutating_call_in_same_turn_is_suppressed(api):
    agent, _ = make_agent(scripted(
        fc(("add_item_to_cart", {"product_id": KEYBOARD, "quantity": 1})),
        fc(("add_item_to_cart", {"product_id": KEYBOARD, "quantity": 1})),  # model repeats itself
        text("Added one keyboard."),
    ))
    reply = agent.handle_message("dup", "add one keyboard")
    assert reply.tool_calls[1].result["duplicate_call_suppressed"] is True
    cart = __import__("tools").get_customer_cart("dup")
    assert cart["items"][0]["quantity"] == 1


def test_same_request_in_a_new_turn_is_executed_again(api):
    agent, _ = make_agent(scripted(fc(("add_item_to_cart", {"product_id": MOUSE})), text("ok")))
    agent.handle_message("again", "add a mouse")
    agent.client.models.policy = scripted(fc(("add_item_to_cart", {"product_id": MOUSE})), text("ok"))
    agent.client.models.calls.clear()
    agent.handle_message("again", "add another mouse")
    assert __import__("tools").get_customer_cart("again")["items"][0]["quantity"] == 2


# --- loop safety bound -------------------------------------------------------

def test_tool_loop_is_bounded(api):
    agent, client = make_agent(lambda c, n: fc(("list_categories", {})), max_tool_iterations=4)
    reply = agent.handle_message("loop", "hi")
    assert reply.stopped_reason == "max_iterations"
    assert len(client.models.calls) == 4
    assert "couldn't finish" in reply.text and "No changes" in reply.text


# --- 20. backend / model failures -------------------------------------------

def test_model_failure_after_mutation_reports_real_partial_state(api):
    def policy(contents, n):
        if n == 1:
            return fc(("add_item_to_cart", {"product_id": KEYBOARD}))
        raise RuntimeError("quota exceeded")

    agent, _ = make_agent(policy)
    reply = agent.handle_message("partial", "add a keyboard and checkout to Cairo")
    assert reply.stopped_reason == "model_error"
    assert "Mechanical Keyboard" in reply.text and "89.99" in reply.text


def test_backend_outage_is_passed_to_model_as_unavailable(api):
    import tools as t

    def policy(contents, n):
        if n == 1:
            return fc(("search_products", {"keyword": "mouse"}))
        err = last_results(contents)[0][1]
        assert err["error_type"] == "backend_unavailable"
        return text("I can't verify product availability right now. Please try again shortly.")

    agent, _ = make_agent(policy)
    t.configure(base_url="http://127.0.0.1:9")
    try:
        reply = agent.handle_message("outage", "is the gaming mouse available?")
    finally:
        t.configure(base_url=api)
    assert "can't verify" in reply.text
    assert reply.tool_calls[0].result["success"] is False


def test_unknown_tool_name_is_rejected(api):
    agent, _ = make_agent(scripted(fc(("drop_database", {})), text("ok")))
    reply = agent.handle_message("x", "hi")
    assert reply.tool_calls[0].result["error_type"] == "validation"


# --- 24. hallucination detection --------------------------------------------

def test_invented_price_triggers_rewrite_from_tool_data(api):
    def policy(contents, n):
        if n == 1:
            return fc(("get_product_details", {"product_id": KEYBOARD}))
        if n == 2:
            return text("The keyboard costs *79.99 EGP* and your order *#555* is confirmed.")  # invented
        assert "SYSTEM CHECK" in contents[-1].parts[0].text
        return text("The *Mechanical Keyboard* costs *89.99 EGP*.")

    agent, client = make_agent(policy)
    reply = agent.handle_message("halluc", "how much is the keyboard?")
    assert reply.text == "The *Mechanical Keyboard* costs *89.99 EGP*."
    assert reply.ungrounded == []
    history_text = " ".join(p.text or "" for c in agent.customer_sessions["halluc"].history for p in c.parts)
    assert "SYSTEM CHECK" not in history_text and "79.99" not in history_text


def test_find_ungrounded_claims_unit():
    evidence = {89.99, 49.99, 139.98, 104.0, 1.0}
    assert find_ungrounded_claims("Total *139.98 EGP*, order *#104*", evidence) == []
    assert find_ungrounded_claims("Total 150.00 EGP, order #7", evidence) == ["#7", "150.00"]
    assert find_ungrounded_claims("الإجمالي ١٣٩٫٩٨ ج.م والطلب رقم ١٠٤", evidence) == []
    assert find_ungrounded_claims("طلب رقم 999", evidence) == ["#999"]
    assert find_ungrounded_claims("track order 77 please", set(), user_text="order 77") == []


def test_evidence_collects_tool_results():
    contents = [types.Content(role="user", parts=[types.Part.from_function_response(
        name="track_order", response={"order": {"id": 12, "total_price": 10.5}})])]
    assert {12.0, 10.5} <= evidence_from_contents(contents)


# --- Gemini configuration -----------------------------------------------------

def test_gemini_client_uses_v1beta():
    client = create_gemini_client(replace(settings, gemini_api_key="test-key-not-real"))
    assert client._api_client._http_options.api_version == "v1beta"


def test_missing_api_key_is_a_clear_error():
    try:
        create_gemini_client(replace(settings, gemini_api_key=""))
    except RuntimeError as exc:
        assert "GEMINI_API_KEY" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


def test_declarations_hide_customer_identity_and_disable_auto_calling(api):
    names = [d.name for d in FUNCTION_DECLARATIONS]
    assert len(names) == 10 and len(set(names)) == 10
    for d in FUNCTION_DECLARATIONS:
        props = (d.parameters.properties if d.parameters else {}) or {}
        assert "customer_name" not in props
    agent, client = make_agent(scripted(text("hi")))
    agent.handle_message("cfg", "hello")
    config = client.models.configs[0]
    assert config.automatic_function_calling.disable is True
    assert config.system_instruction.startswith(agent_mod.SYSTEM_INSTRUCTION)
    assert "ENGLISH" in config.system_instruction  # per-turn language pin


def test_history_trim_never_splits_tool_pairs():
    def user(t):
        return types.Content(role="user", parts=[types.Part(text=t)])

    call = types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name="x", args={}))])
    resp = types.Content(role="user", parts=[types.Part.from_function_response(name="x", response={})])
    model = types.Content(role="model", parts=[types.Part(text="ok")])
    history = [user("1"), call, resp, model, user("2"), call, resp, model, user("3"), model]
    trimmed = _trim_history(history, 2)
    assert trimmed[0].parts[0].text == "2" and len(trimmed) == 6


def test_rate_limit_429_is_waited_out(api, monkeypatch):
    """Free-tier 429s are retried after the delay Google suggests, not shown to the customer."""
    from google.genai import errors as genai_errors

    sleeps: list[float] = []
    monkeypatch.setattr(agent_mod.time, "sleep", lambda s: sleeps.append(s))
    err = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                     "message": "Quota exceeded for metric: free_tier_requests. Please retry in 3.5s."}}

    def policy(contents, n):
        if n <= 2:
            raise genai_errors.ClientError(429, err)
        return text("Hello! How can I help?")

    agent, _ = make_agent(policy)
    reply = agent.handle_message("rl", "hi")
    assert reply.text == "Hello! How can I help?" and reply.stopped_reason == "completed"
    assert sleeps == [4.5, 4.5]


def test_non_retryable_gemini_error_fails_fast(api, monkeypatch):
    from google.genai import errors as genai_errors

    monkeypatch.setattr(agent_mod.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("no sleep")))

    def policy(contents, n):
        raise genai_errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid"}})

    agent, _ = make_agent(policy)
    assert agent.handle_message("bad", "hi").stopped_reason == "model_error"
