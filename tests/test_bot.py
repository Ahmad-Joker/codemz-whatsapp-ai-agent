"""WhatsApp ingress tests using genuine Neonize protobuf ``MessageEv`` objects.

The live socket is replaced by a recording fake client; message filtering,
identity resolution, de-duplication and session routing are the real code.
"""

from __future__ import annotations

import time
from dataclasses import replace
from itertools import count

from neonize.events import MessageEv

import bot
from agent import ShoppingAgent
from bot import MessageDeduplicator, WhatsAppRouter, extract_text, resolve_sender
from config import settings
from conftest import KEYBOARD, MOUSE, FakeGeminiClient, fc, text

_ids = count(1)


def make_msg(body="hello", user="201001234567", server="s.whatsapp.net", alt_user="", alt_server="",
             from_me=False, group=False, msg_id=None, extended=False, ts=None) -> MessageEv:
    ev = MessageEv()
    ev.Info.ID = msg_id or f"MSG{next(_ids)}"
    ev.Info.Timestamp = int(ts if ts is not None else time.time())
    src = ev.Info.MessageSource
    src.Sender.User, src.Sender.Server = user, server
    if alt_user:
        src.SenderAlt.User, src.SenderAlt.Server = alt_user, alt_server
    src.Chat.User, src.Chat.Server = (("120363", "g.us") if group else (user, server))
    src.IsFromMe = from_me
    src.IsGroup = group
    if extended:
        ev.Message.extendedTextMessage.text = body
    else:
        ev.Message.conversation = body
    return ev


class FakeWAClient:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def reply_message(self, message, quoted):
        self.sent.append((quoted.Info.MessageSource.Sender.User, message))

    def send_chat_presence(self, *a):
        pass


class EchoAgent:
    def __init__(self):
        self.seen: list[tuple[str, str, str | None]] = []

    def handle_message(self, customer_id, text, phone=None):
        self.seen.append((customer_id, text, phone))
        return type("R", (), {"text": f"echo:{text}"})()


def router(agent=None, **cfg):
    # Never inherit the developer's real .env (e.g. their ALLOWED_NUMBERS) in tests.
    base = replace(settings, allowed_numbers=[], reply_in_groups=False)
    return WhatsAppRouter(agent or EchoAgent(), replace(base, **cfg))


def test_text_extraction_plain_and_extended():
    assert extract_text(make_msg("hi")) == "hi"
    assert extract_text(make_msg("quoted reply", extended=True)) == "quoted reply"
    empty = make_msg("")
    assert extract_text(empty) == ""


def test_identity_from_phone_jid_ignores_device_and_formatting():
    ident = resolve_sender(make_msg(user="201001234567"))
    assert ident.customer_id == "201001234567" and ident.phone == "201001234567"


def test_identity_from_lid_uses_sender_alt_phone():
    ident = resolve_sender(make_msg(user="98765432101234", server="lid",
                                    alt_user="201009999999", alt_server="s.whatsapp.net"))
    assert ident.customer_id == "201009999999"


def test_identity_lid_only_is_stable_but_not_a_phone():
    ident = resolve_sender(make_msg(user="98765432101234", server="lid"))
    assert ident.customer_id == "lid_98765432101234" and ident.phone is None


def test_own_messages_groups_and_empty_messages_are_ignored():
    r = router()
    assert r.should_handle(make_msg(from_me=True)) == (False, "from_me")
    assert r.should_handle(make_msg(group=True)) == (False, "group")
    assert r.should_handle(make_msg("   ")) == (False, "no_text")
    assert r.should_handle(make_msg(ts=time.time() - 3600)) == (False, "too_old")
    assert r.should_handle(make_msg())[0] is True


def test_duplicate_delivery_processed_once():
    agent = EchoAgent()
    r = router(agent)
    client = FakeWAClient()
    msg = make_msg("add a mouse", msg_id="SAME-ID")
    r.on_message(client, msg)
    r.on_message(client, msg)  # redelivered after reconnect
    assert len(agent.seen) == 1 and len(client.sent) == 1


def test_deduplicator_capacity():
    d = MessageDeduplicator(capacity=2)
    assert d.first_time("a") and d.first_time("b") and not d.first_time("a")
    assert d.first_time("c")  # evicts "a"
    assert d.first_time("a")


def test_allow_list():
    r = router(allowed_numbers=["201000000001"])
    assert r.should_handle(make_msg(user="201000000001"))[0] is True
    assert r.should_handle(make_msg(user="201000000002")) == (False, "not_allowed")


def test_reply_is_sent_to_same_chat_with_agent_text():
    agent = EchoAgent()
    client = FakeWAClient()
    router(agent).on_message(client, make_msg("مرحبا", user="201005555555"))
    assert agent.seen == [("201005555555", "مرحبا", "201005555555")]
    assert client.sent == [("201005555555", "echo:مرحبا")]


def test_agent_crash_still_answers_politely():
    class Boom:
        def handle_message(self, *a, **k):
            raise RuntimeError("boom")

    client = FakeWAClient()
    router(Boom()).on_message(client, make_msg("عايز ماوس"))
    assert "عذرًا" in client.sent[0][1]


def test_send_failure_is_retried(monkeypatch):
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)

    class Flaky(FakeWAClient):
        attempts = 0

        def reply_message(self, message, quoted):
            Flaky.attempts += 1
            if Flaky.attempts < 2:
                raise ConnectionError("socket closed")
            super().reply_message(message, quoted)

    client = Flaky()
    router().on_message(client, make_msg("hi"))
    assert Flaky.attempts == 2 and len(client.sent) == 1


def test_two_whatsapp_customers_get_separate_carts_end_to_end(api):
    """Two phones talk to the real agent+backend through the router; carts never mix."""
    def policy(contents, n):
        last_user = next(p.text for c in reversed(contents) for p in c.parts if p.text)
        if contents[-1].parts[0].text:  # new user message -> add the product they asked for
            pid = KEYBOARD if "keyboard" in last_user else MOUSE
            return fc(("add_item_to_cart", {"product_id": pid}), ("get_customer_cart", {}))
        cart = [p.function_response.response for p in contents[-1].parts][1]
        return text("Cart: " + ", ".join(i["product_name"] for i in cart["items"]))

    agent = ShoppingAgent(client=FakeGeminiClient(policy))
    r = router(agent)
    client = FakeWAClient()
    r.on_message(client, make_msg("add a keyboard", user="201000000001"))
    r.on_message(client, make_msg("add a mouse", user="201000000002"))

    assert client.sent == [("201000000001", "Cart: Mechanical Keyboard"),
                           ("201000000002", "Cart: Wireless Gaming Mouse")]
    assert set(agent.customer_sessions) == {"201000000001", "201000000002"}


def test_build_client_registers_handlers_without_connecting(tmp_path, monkeypatch):
    """The real Neonize client can be constructed and wired (no network)."""
    cfg = replace(settings, whatsapp_session_db=str(tmp_path / "wa.sqlite3"))
    client = bot.build_client(router(), cfg)
    from neonize.events import EVENT_TO_INT, ConnectedEv, LoggedOutEv, MessageEv as Ev

    for ev in (Ev, ConnectedEv, LoggedOutEv):
        assert EVENT_TO_INT[ev] in client.event.list_func


def test_qr_watchdog_restarts_expired_pairing(monkeypatch):
    import threading as th

    monkeypatch.setattr(bot, "QR_EXPIRY_SECONDS", 0)

    class C:
        stopped = False

        def stop(self):
            C.stopped = True

    state = bot.PairingState(last_qr_at=time.time() - 1)
    bot._qr_watchdog(C(), state, th.Event())
    assert C.stopped and state.restart_requested


def test_qr_watchdog_does_nothing_once_connected():
    import threading as th

    class C:
        def stop(self):
            raise AssertionError("must not stop a connected client")

    bot._qr_watchdog(C(), bot.PairingState(last_qr_at=1.0, connected=True), th.Event())


def test_should_restart_pairing_decisions():
    P = bot.PairingState
    assert bot.should_restart_pairing(P(last_qr_at=5.0), user_quit=False)           # WhatsApp timed out the QR
    assert bot.should_restart_pairing(P(restart_requested=True), user_quit=False)  # watchdog stopped it
    assert not bot.should_restart_pairing(P(last_qr_at=5.0), user_quit=True)       # Ctrl+C
    assert not bot.should_restart_pairing(P(last_qr_at=5.0, connected=True), user_quit=False)  # logged out
    assert not bot.should_restart_pairing(P(), user_quit=False)                    # never even got a QR
