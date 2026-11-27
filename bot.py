"""INGRESS layer: live WhatsApp bot built on Neonize (whatsmeow).

Run::

    python bot.py

On first start a QR code is printed in the terminal and saved to
``whatsapp_qr.png``. On the phone: WhatsApp -> Settings -> Linked devices ->
Link a device, and scan it. The session is stored in ``whatsapp_session.sqlite3``
so later starts reconnect without a QR (delete that file to re-pair).

For every incoming private text message the bot:
1. ignores messages sent by itself, group/broadcast messages and duplicates;
2. derives the customer identity from the authenticated sender JID
   (phone number; LID-only senders get a stable ``lid_<id>`` identity);
3. hands the text to the shared :class:`agent.ShoppingAgent`, whose
   ``customer_sessions[phone]`` keeps memory and cart ownership separate;
4. replies in the same chat.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Optional, Protocol

import requests

import tools
from config import Settings, settings, setup_logging

logger = logging.getLogger("bot")

MAX_MESSAGE_AGE_SECONDS = 15 * 60  # do not answer a backlog of very old messages after downtime


@dataclass(frozen=True)
class SenderIdentity:
    """Who sent a message, derived only from WhatsApp's authenticated metadata."""

    customer_id: str  # key for customer_sessions and the backend cart
    phone: Optional[str]  # E.164 digits when known


class AgentLike(Protocol):
    def handle_message(self, customer_id: str, text: str, phone: Optional[str] = None) -> Any: ...


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without a live connection)
# ---------------------------------------------------------------------------

def extract_text(message_ev: Any) -> str:
    """Return the text of a WhatsApp message (plain or extended text), else ''."""
    msg = message_ev.Message
    if msg.conversation:
        return msg.conversation
    if msg.HasField("extendedTextMessage") and msg.extendedTextMessage.text:
        return msg.extendedTextMessage.text
    return ""


def resolve_sender(message_ev: Any) -> Optional[SenderIdentity]:
    """Map the sender JID to a stable customer identity.

    WhatsApp may address a sender by phone number (``@s.whatsapp.net``) or by a
    privacy LID (``@lid``); in the latter case ``SenderAlt`` usually carries the
    phone-number JID. Device suffixes are ignored so all of a person's devices
    share one session.
    """
    source = message_ev.Info.MessageSource
    candidates = [source.Sender, source.SenderAlt]
    for jid in candidates:
        if jid.User and jid.Server == "s.whatsapp.net":
            digits = "".join(ch for ch in jid.User if ch.isdigit())
            if digits:
                return SenderIdentity(customer_id=digits, phone=digits)
    for jid in candidates:
        if jid.User and jid.Server == "lid":
            return SenderIdentity(customer_id=f"lid_{jid.User}", phone=None)
    return None


class MessageDeduplicator:
    """Remembers recently seen message IDs (WhatsApp can redeliver after reconnects)."""

    def __init__(self, capacity: int = 5000) -> None:
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._capacity = capacity
        self._lock = threading.Lock()

    def first_time(self, message_id: str) -> bool:
        with self._lock:
            if message_id in self._seen:
                return False
            self._seen[message_id] = None
            if len(self._seen) > self._capacity:
                self._seen.popitem(last=False)
            return True


class WhatsAppRouter:
    """Decides whether to answer a message and routes it to the agent."""

    def __init__(self, agent: AgentLike, cfg: Settings = settings, executor: Optional[ThreadPoolExecutor] = None):
        self.agent = agent
        self.cfg = cfg
        self.dedup = MessageDeduplicator()
        self.executor = executor  # None -> handle synchronously (tests)

    def should_handle(self, message_ev: Any) -> tuple[bool, str]:
        info = message_ev.Info
        source = info.MessageSource
        if source.IsFromMe:
            return False, "from_me"
        if source.Chat.Server in ("broadcast", "newsletter") or source.Chat.User == "status":
            return False, "broadcast"
        if source.IsGroup and not self.cfg.reply_in_groups:
            return False, "group"
        if not extract_text(message_ev).strip():
            return False, "no_text"
        ts = int(info.Timestamp or 0)
        if ts > 1_000_000_000_000:  # milliseconds
            ts //= 1000
        if ts and time.time() - ts > MAX_MESSAGE_AGE_SECONDS:
            return False, "too_old"
        identity = resolve_sender(message_ev)
        if identity is None:
            return False, "unknown_sender"
        if self.cfg.allowed_numbers and identity.phone not in self.cfg.allowed_numbers \
                and identity.customer_id not in self.cfg.allowed_numbers:
            return False, "not_allowed"
        if not self.dedup.first_time(info.ID):
            return False, "duplicate"
        return True, "ok"

    def on_message(self, client: Any, message_ev: Any) -> None:
        handle, reason = self.should_handle(message_ev)
        if not handle:
            if reason == "not_allowed":
                # Visible at INFO so a mis-typed allow-list (or a privacy LID sender
                # with no phone number) is easy to diagnose. Number is masked.
                ident = resolve_sender(message_ev)
                shown = ident.customer_id if ident else "?"
                logger.info("ignored message from %s***%s (not in ALLOWED_NUMBERS)", shown[:4], shown[-2:])
            else:
                logger.debug("skip message %s (%s)", message_ev.Info.ID, reason)
            return
        if self.executor is not None:
            self.executor.submit(self._process, client, message_ev)
        else:
            self._process(client, message_ev)

    def _process(self, client: Any, message_ev: Any) -> None:
        identity = resolve_sender(message_ev)
        assert identity is not None
        text = extract_text(message_ev).strip()
        masked = identity.customer_id[:4] + "***"
        logger.info("message from %s (%d chars)", masked, len(text))
        _send_typing(client, message_ev)
        try:
            reply = self.agent.handle_message(identity.customer_id, text, phone=identity.phone)
            reply_text = getattr(reply, "text", str(reply))
        except Exception:  # noqa: BLE001
            logger.exception("agent failed for %s", masked)
            reply_text = ("عذرًا، حدث خطأ غير متوقع. حاول مرة أخرى بعد قليل."
                          if any("؀" <= ch <= "ۿ" for ch in text)
                          else "Sorry, something went wrong on our side. Please try again shortly.")
        if not reply_text:
            return
        for attempt in range(3):
            try:
                client.reply_message(reply_text, message_ev)
                logger.info("replied to %s", masked)
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("send failed (attempt %d): %s", attempt + 1, exc)
                time.sleep(1.5 * (attempt + 1))
        logger.error("giving up sending reply to %s", masked)


def _send_typing(client: Any, message_ev: Any) -> None:
    """Show 'typing…' while the agent works (best effort)."""
    try:
        from neonize.utils.enum import ChatPresence, ChatPresenceMedia

        client.send_chat_presence(
            message_ev.Info.MessageSource.Chat,
            ChatPresence.CHAT_PRESENCE_COMPOSING,
            ChatPresenceMedia.CHAT_PRESENCE_MEDIA_TEXT,
        )
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Live client wiring
# ---------------------------------------------------------------------------

def _save_qr(data_qr: bytes, png_path: str) -> None:
    import segno

    qr = segno.make_qr(data_qr)
    try:
        qr.terminal(compact=True)
    except Exception:  # noqa: BLE001 - some consoles cannot render block characters
        pass
    qr.save(png_path, scale=8, border=2)
    print(
        f"\n>>> Scan the QR code above (also saved to {png_path}) with your phone:\n"
        "    WhatsApp -> Settings -> Linked devices -> Link a device\n"
        "    The code refreshes every ~20 seconds; a new one is printed automatically.\n",
        flush=True,
    )


@dataclass
class PairingState:
    """Tracks QR pairing so an expired QR session can be restarted automatically."""

    last_qr_at: float = 0.0
    connected: bool = False
    restart_requested: bool = False


# WhatsApp shows a handful of codes (~20 s each) and then ends the pairing attempt.
QR_EXPIRY_SECONDS = 65  # first code lives 60 s; later ones ~20 s


def build_client(router: WhatsAppRouter, cfg: Settings = settings, state: Optional[PairingState] = None):
    """Create the Neonize client and register all event handlers."""
    state = state if state is not None else PairingState()
    from neonize.client import NewClient
    from neonize.events import (
        ConnectedEv,
        ConnectFailureEv,
        DisconnectedEv,
        LoggedOutEv,
        MessageEv,
        PairStatusEv,
        StreamReplacedEv,
        TemporaryBanEv,
    )

    client = NewClient(cfg.whatsapp_session_db)

    @client.event.qr
    def on_qr(_client, data_qr: bytes) -> None:
        state.last_qr_at = time.time()
        _save_qr(data_qr, cfg.whatsapp_qr_png)

    @client.event(ConnectedEv)
    def on_connected(_client, _ev) -> None:
        state.connected = True
        logger.info("WhatsApp connected — the bot is live and listening for messages.")
        print("\n✅ WhatsApp connected. Send a message to the linked number to talk to the agent.\n", flush=True)

    @client.event(PairStatusEv)
    def on_pair(_client, ev) -> None:
        logger.info("Paired successfully with WhatsApp account %s", ev.ID.User[:4] + "***")

    @client.event(DisconnectedEv)
    def on_disconnected(_client, _ev) -> None:
        logger.warning("Disconnected from WhatsApp — whatsmeow will try to reconnect automatically.")

    @client.event(ConnectFailureEv)
    def on_connect_failure(_client, ev) -> None:
        logger.error("Connection failure: %s", ev)

    @client.event(StreamReplacedEv)
    def on_stream_replaced(_client, _ev) -> None:
        logger.error("Another process connected with the same session; this one was replaced.")

    @client.event(TemporaryBanEv)
    def on_ban(_client, ev) -> None:
        logger.error("WhatsApp temporary ban: %s", ev)

    @client.event(LoggedOutEv)
    def on_logged_out(_client, ev) -> None:
        logger.error(
            "Logged out by WhatsApp (%s). Delete %s and restart to scan a new QR code.",
            ev, cfg.whatsapp_session_db,
        )

    @client.event(MessageEv)
    def on_message(client_, message_ev) -> None:
        try:
            router.on_message(client_, message_ev)
        except Exception:  # noqa: BLE001 - never let one message kill the event loop
            logger.exception("error while routing message")

    return client


MAX_PAIRING_ROUNDS = 10  # ~20 minutes of fresh QR codes before giving up


def should_restart_pairing(state: PairingState, user_quit: bool) -> bool:
    """After connect() returns: start a new QR round only if we were still pairing.

    True when the pairing window closed (by WhatsApp's own timeout or by our
    watchdog) without a scan. False when the user pressed Ctrl+C or a session
    that had connected ended (logout / replaced), which needs a human decision.
    """
    if user_quit or state.connected:
        return False
    return state.restart_requested or state.last_qr_at > 0


def _qr_watchdog(client: Any, state: PairingState, stop: threading.Event) -> None:
    """If QR codes stop arriving and we never connected, the pairing window closed:
    stop this client so main() starts a fresh pairing attempt with new codes."""
    while not stop.wait(2):
        if state.connected:
            return
        if state.last_qr_at and time.time() - state.last_qr_at > QR_EXPIRY_SECONDS:
            state.restart_requested = True
            logger.info("QR pairing window expired; restarting pairing.")
            try:
                client.stop()
            except Exception:  # noqa: BLE001
                logger.exception("could not stop expired client")
            return


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _configure_console()
    setup_logging()
    if not settings.has_gemini_key:
        print("ERROR: GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        return 2
    try:
        requests.get(f"{tools.get_backend_url()}/health", timeout=3).raise_for_status()
    except requests.RequestException:
        print(f"ERROR: backend not reachable at {tools.get_backend_url()}. "
              "Start it first: cd backend && uvicorn main:app --port 8000")
        return 3

    from agent import ShoppingAgent

    agent = ShoppingAgent()
    pool = ThreadPoolExecutor(max_workers=settings.worker_threads, thread_name_prefix="wa-worker")
    router = WhatsAppRouter(agent, settings, executor=pool)
    if settings.allowed_numbers:
        logger.info("Allow-list active: %d number(s)", len(settings.allowed_numbers))

    # Neonize swallows Ctrl+C inside connect(); remember it ourselves so an expired
    # QR (connect returns on its own) is told apart from the user quitting.
    user_quit = threading.Event()

    def _on_sigint(signum, frame):  # noqa: ARG001
        user_quit.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _on_sigint)

    backoff = 5
    failures = 0
    pairing_rounds = 0
    try:
        while failures < 5:
            state = PairingState()
            client = build_client(router, settings, state)
            stop_watch = threading.Event()
            threading.Thread(target=_qr_watchdog, args=(client, state, stop_watch), daemon=True).start()
            try:
                logger.info("Connecting to WhatsApp...")
                client.connect()  # blocks until Ctrl+C / stop; whatsmeow auto-reconnects internally
            except KeyboardInterrupt:
                break
            except Exception as exc:  # noqa: BLE001
                failures += 1
                logger.error("WhatsApp client error: %s — retrying in %ss", exc, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            finally:
                stop_watch.set()
            if not should_restart_pairing(state, user_quit.is_set()):
                break  # Ctrl+C, or a connected session ended (e.g. logged out)
            pairing_rounds += 1
            if pairing_rounds > MAX_PAIRING_ROUNDS:
                print("\n>>> No QR code was scanned for a long time. Run `python bot.py` again when ready.\n")
                break
            print("\n>>> The QR code expired before it was scanned. Generating a new one...\n", flush=True)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        logger.info("Bot stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
