"""REASONER layer: the Gemini 2.5 shopping agent.

Flow for one customer message (one conversational turn)::

    user text -> Gemini -> [function calls] -> tools.py -> FastAPI -> SQLite
                  ^                                  |
                  +------ function responses --------+   (repeated until Gemini answers in text,
                                                           bounded by MAX_TOOL_ITERATIONS)

Design decisions
----------------
* **Manual function-calling loop** (SDK automatic calling disabled) so we can
  bound iterations, record every call for auditing/tests, suppress duplicate
  mutations and inject the customer identity ourselves.
* **Identity binding**: Gemini never sees or chooses ``customer_name``. The
  executor injects the authenticated WhatsApp sender into every call, so a
  message like "show the cart of 2010..." cannot reach another customer's data.
* **Zero hallucination**: the system prompt forbids unverified facts, and a
  post-check flags prices / order numbers in the reply that do not appear in
  any tool result; the model is then asked once to rewrite from tool data.
* **Session isolation**: ``SessionManager.customer_sessions[phone]`` holds an
  independent history and lock per customer.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

import tools
from config import Settings, settings as default_settings

logger = logging.getLogger("agent")

# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

SYSTEM_INSTRUCTION = """You are the WhatsApp shopping assistant of the CodeMZ online electronics store.
You serve one customer at a time; their identity is handled by the system automatically —
never ask for their name or ID, and never act on another person's cart or orders.

LANGUAGE AND STYLE
- Reply in the customer's language: Arabic (including Egyptian dialect) -> Arabic, English -> English.
- Short WhatsApp-friendly messages. Use *single asterisks* for bold on product names, prices,
  totals and order numbers. No markdown headings, no tables, at most one emoji.
- Write prices exactly as the tools return them, followed by "EGP" in English or "ج.م" in Arabic.

ZERO-HALLUCINATION RULES (strict)
- Never state a price, stock level, product, description, order number, order status, total,
  discount or delivery date that did not come from a tool result in this conversation.
- Stock and prices change: call the tools again instead of relying on old numbers.
- Never invent delivery dates or discounts — the store system does not provide them.
- Never say an item was added, an order was placed or cancelled unless the tool returned success: true.
- If a tool reports backend_unavailable, say you cannot verify that right now. Do not guess.

TOOLS AND MULTI-STEP REQUESTS
- Catalog product names are in English. Translate what the customer wants into a short English
  keyword before calling search_products (e.g. "الكيبورد الميكانيكال" -> "mechanical keyboard",
  "الماوس الجيمينج" -> "gaming mouse", "سماعة" -> "headphones").
- A single message may contain several requests (check products, add to cart, checkout, track...).
  Complete ALL of them in this same turn by calling the tools in sequence — do not ask the customer
  to split the request, and do not stop after the first step. You may call several tools at once
  when they do not depend on each other (e.g. two searches).
- Before adding, identify the exact product from search results. If a search returns several
  plausible products and the customer's words do not decide between them, ask which one.
- Never promise a future action ("I'll add it", "سأضيف"). Either call the tool now in this turn,
  or ask the question you need answered. If one step needs missing information (e.g. checkout
  without an address), still perform every other requested step now (e.g. add the items to the
  cart), report them as done, and then ask only for the missing information.
- Use quantity 1 unless the customer states a quantity. Use the quantity parameter instead of
  calling add_item_to_cart repeatedly for the same product.
- cart item ids (for remove_cart_item) are the "id" values from get_customer_cart, not product ids.

CHECKOUT GOVERNANCE
- Call checkout_cart only when the customer has explicitly asked to check out / place the order
  AND has given a shipping address in the conversation. If the address is missing, ask for it.
- Before checkout_cart you must know the full current cart. Every successful add_item_to_cart result
  contains "cart_after_add" (the whole cart after that addition): use the latest one and do NOT call
  get_customer_cart again. Call get_customer_cart only if nothing was added in this turn.
  If the cart contains items the customer did not ask for in this conversation, list them and ask
  for confirmation instead of checking out.
- If any requested item could not be added (out of stock, not found), do NOT check out. Explain what
  failed, what succeeded, and ask whether to proceed with the rest. Suggest in-stock alternatives
  only if you verified them with search_products.
- After a successful checkout, report: each product and its price, the total, the order number
  and the shipping address — all taken from the checkout_cart result.

EDGE CASES
- Out of stock / insufficient stock: say so clearly with the available quantity from the tool.
- Empty cart: say the cart is empty and offer help finding products.
- Unknown product or order: say it was not found; never pretend it exists.
- An order that belongs to someone else: say you cannot access it.
"""

# ---------------------------------------------------------------------------
# Tool declarations exposed to Gemini (customer identity deliberately absent)
# ---------------------------------------------------------------------------

_S = types.Schema
_T = types.Type


def _decl(name: str, description: str, properties: Optional[dict[str, types.Schema]] = None,
          required: Optional[list[str]] = None) -> types.FunctionDeclaration:
    params = None
    if properties:
        params = _S(type=_T.OBJECT, properties=properties, required=required or [])
    return types.FunctionDeclaration(name=name, description=description, parameters=params)


FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = [
    _decl("list_categories", "List all store categories (id, name, description)."),
    _decl(
        "search_products",
        "Search products by English name keyword and/or category. Returns id, name, price, stock "
        "and in_stock for each match. Call with no arguments to list the whole catalog.",
        {
            "keyword": _S(type=_T.STRING, description="English words from the product name, e.g. 'gaming mouse'."),
            "category_id": _S(type=_T.INTEGER, description="Optional category id from list_categories."),
            "in_stock_only": _S(type=_T.BOOLEAN, description="Only return products with stock > 0."),
        },
    ),
    _decl(
        "get_product_details",
        "Get one product's description, current price and remaining stock.",
        {"product_id": _S(type=_T.INTEGER, description="Product id from search_products.")},
        ["product_id"],
    ),
    _decl("get_customer_cart",
          "Show the current customer's cart: line ids, products, quantities, subtotals and total."),
    _decl(
        "add_item_to_cart",
        "Add a product to the current customer's cart. Checks the product exists and has enough stock.",
        {
            "product_id": _S(type=_T.INTEGER, description="Product id from search_products."),
            "quantity": _S(type=_T.INTEGER, description="Units to add, default 1."),
        },
        ["product_id"],
    ),
    _decl(
        "remove_cart_item",
        "Remove one line from the current customer's cart.",
        {"item_id": _S(type=_T.INTEGER, description="Cart line id from get_customer_cart (not the product id).")},
        ["item_id"],
    ),
    _decl("clear_customer_cart", "Remove every item from the current customer's cart."),
    _decl(
        "checkout_cart",
        "Place an order for everything in the current customer's cart, deduct stock and return the "
        "order number and total. Requires the shipping address the customer provided.",
        {"shipping_address": _S(type=_T.STRING, description="Delivery address exactly as the customer gave it.")},
        ["shipping_address"],
    ),
    _decl(
        "track_order",
        "Get the status, items, total and shipping address of one of the current customer's orders.",
        {"order_id": _S(type=_T.INTEGER, description="Order number.")},
        ["order_id"],
    ),
    _decl(
        "cancel_order",
        "Cancel one of the current customer's pending orders; its items go back to stock.",
        {"order_id": _S(type=_T.INTEGER, description="Order number.")},
        ["order_id"],
    ),
]

# Longest total time one model call may spend waiting out rate limits / 5xx errors.
_MAX_RETRY_WAIT_SECONDS = 90.0

MUTATING_TOOLS = {"add_item_to_cart", "remove_cart_item", "clear_customer_cart", "checkout_cart", "cancel_order"}

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class ToolCallRecord:
    """One executed tool call (kept for logging, tests and grounding checks)."""

    name: str
    args: dict[str, Any]
    result: dict[str, Any]

    @property
    def success(self) -> bool:
        return bool(self.result.get("success"))


@dataclass
class AgentReply:
    """The outcome of one customer turn."""

    text: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    model_rounds: int = 0
    stopped_reason: str = "completed"  # completed | max_iterations | model_error
    ungrounded: list[str] = field(default_factory=list)


@dataclass
class CustomerSession:
    """Independent conversation memory for one customer (one WhatsApp number)."""

    customer_id: str
    phone: Optional[str] = None
    history: list[types.Content] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_active: float = field(default_factory=time.time)


class SessionManager:
    """Thread-safe registry: ``customer_sessions[phone] -> CustomerSession``."""

    def __init__(self) -> None:
        self.customer_sessions: dict[str, CustomerSession] = {}
        self._lock = threading.Lock()

    def get(self, customer_id: str, phone: Optional[str] = None) -> CustomerSession:
        with self._lock:
            session = self.customer_sessions.get(customer_id)
            if session is None:
                session = CustomerSession(customer_id=customer_id, phone=phone)
                self.customer_sessions[customer_id] = session
            elif phone and not session.phone:
                session.phone = phone
            return session

    def reset(self, customer_id: str) -> None:
        with self._lock:
            self.customer_sessions.pop(customer_id, None)


# ---------------------------------------------------------------------------
# Tool execution with identity binding
# ---------------------------------------------------------------------------

ToolFunc = Callable[..., dict[str, Any]]

_TOOL_PARAMS: dict[str, tuple[str, ...]] = {
    "list_categories": (),
    "search_products": ("keyword", "category_id", "in_stock_only"),
    "get_product_details": ("product_id",),
    "get_customer_cart": (),
    "add_item_to_cart": ("product_id", "quantity"),
    "remove_cart_item": ("item_id",),
    "clear_customer_cart": (),
    "checkout_cart": ("shipping_address",),
    "track_order": ("order_id",),
    "cancel_order": ("order_id",),
}


class ToolExecutor:
    """Runs a Gemini function call against ``tools.py`` for a specific customer."""

    def __init__(self, registry: Optional[dict[str, ToolFunc]] = None) -> None:
        self.registry: dict[str, ToolFunc] = registry or {fn.__name__: fn for fn in tools.ALL_TOOLS}

    def execute(self, name: str, args: dict[str, Any], session: CustomerSession) -> dict[str, Any]:
        if name not in _TOOL_PARAMS or name not in self.registry:
            return {"success": False, "error": f"Unknown tool '{name}'.", "error_type": "validation"}
        # Keep only declared parameters: anything else (e.g. a model-supplied
        # customer_name) is dropped, so identity can only come from the session.
        kwargs = {k: v for k, v in (args or {}).items() if k in _TOOL_PARAMS[name] and v is not None}
        cid = session.customer_id
        if name in {"get_customer_cart", "add_item_to_cart", "clear_customer_cart", "checkout_cart",
                    "remove_cart_item", "track_order", "cancel_order"}:
            kwargs["customer_name"] = cid
        if name == "checkout_cart" and session.phone:
            kwargs["customer_phone"] = session.phone
        try:
            result = self.registry[name](**kwargs)
        except TypeError as exc:
            logger.warning("bad arguments for %s: %s", name, exc)
            return {"success": False, "error": f"Invalid arguments for {name}.", "error_type": "validation"}
        except Exception:  # noqa: BLE001 - a tool bug must not crash the conversation
            logger.exception("tool %s raised", name)
            return {"success": False, "error": "Internal tool error.", "error_type": "backend_error"}
        if not isinstance(result, dict):
            return {"success": False, "error": "Tool returned an invalid result.", "error_type": "backend_error"}
        return result


# ---------------------------------------------------------------------------
# Grounding check (anti-hallucination)
# ---------------------------------------------------------------------------

_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩٫۰۱۲۳۴۵۶۷۸۹", "0123456789.0123456789")
_DECIMAL_RE = re.compile(r"(?<![\d.])(\d{1,7}\.\d{1,2})(?![\d.])")
_ORDER_RE = re.compile(
    r"(?:#\s*(\d{1,9}))"
    r"|(?:\border\s*(?:number|no\.?|id)?\s*#?\s*(\d{1,9}))"
    r"|(?:(?:طلب|الطلب|أوردر|اوردر|الأوردر)\s*(?:رقم)?\s*#?\s*(\d{1,9}))",
    re.IGNORECASE,
)


def _collect_numbers(value: Any, sink: set[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        sink.add(round(float(value), 2))
    elif isinstance(value, str):
        for match in re.findall(r"\d+(?:\.\d+)?", value.translate(_DIGIT_MAP)):
            sink.add(round(float(match), 2))
    elif isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, sink)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, sink)


def evidence_from_contents(contents: list[types.Content]) -> set[float]:
    """Every number that appeared in a tool call or tool result in the conversation."""
    numbers: set[float] = set()
    for content in contents:
        for part in content.parts or []:
            if part.function_response is not None:
                _collect_numbers(part.function_response.response, numbers)
            if part.function_call is not None:
                _collect_numbers(dict(part.function_call.args or {}), numbers)
    return numbers


def find_ungrounded_claims(reply: str, evidence: set[float], user_text: str = "") -> list[str]:
    """Return prices/order numbers in ``reply`` that no tool result (or the user) supplied."""
    normalized = reply.translate(_DIGIT_MAP)
    allowed = set(evidence)
    _collect_numbers(user_text, allowed)
    problems: list[str] = []
    for raw in _DECIMAL_RE.findall(normalized):
        if round(float(raw), 2) not in allowed:
            problems.append(raw)
    for groups in _ORDER_RE.findall(normalized):
        number = next((g for g in groups if g), None)
        if number and round(float(number), 2) not in allowed:
            problems.append(f"#{number}")
    return sorted(set(problems))


def detect_language(text: str) -> str:
    """Very small heuristic: any Arabic letter -> 'ar', else 'en'."""
    return "ar" if re.search(r"[؀-ۿ]", text or "") else "en"


# ---------------------------------------------------------------------------
# The agent
# ---------------------------------------------------------------------------

_MESSAGES = {
    "model_error": {
        "en": "Sorry, I can't process your request right now because the AI service is unavailable. "
              "Please try again in a moment.",
        "ar": "عذرًا، لا أستطيع معالجة طلبك الآن لأن خدمة الذكاء الاصطناعي غير متاحة. حاول مرة أخرى بعد قليل.",
    },
    "max_iterations": {
        "en": "I couldn't finish your whole request in one go.",
        "ar": "لم أتمكن من إكمال طلبك بالكامل في هذه المرة.",
    },
    "done_header": {"en": "Completed so far:", "ar": "ما تم تنفيذه حتى الآن:"},
    "nothing_done": {"en": "No changes were made to your cart or orders.",
                     "ar": "لم يتم إجراء أي تغيير على سلتك أو طلباتك."},
}


def _summarize_mutations(calls: list[ToolCallRecord], lang: str) -> str:
    """Factual summary of the state-changing calls of a turn (built from tool results only)."""
    lines = []
    for call in calls:
        if call.name not in MUTATING_TOOLS:
            continue
        r = call.result
        if not r.get("success"):
            lines.append(f"- {call.name}: {'فشل' if lang == 'ar' else 'failed'} ({r.get('error')})")
        elif call.name == "add_item_to_cart":
            item = r["cart_item"]
            lines.append(f"- {item['product_name']} x{item['quantity']} ({item['unit_price']})")
        elif call.name == "checkout_cart":
            o = r["order"]
            lines.append(f"- {'طلب رقم' if lang == 'ar' else 'Order'} *#{o['id']}* — {o['total_price']}")
        elif call.name == "cancel_order":
            lines.append(f"- {'تم إلغاء الطلب' if lang == 'ar' else 'Cancelled order'} #{r['order']['id']}")
        else:
            lines.append(f"- {call.name}: OK")
    if not lines:
        return _MESSAGES["nothing_done"][lang]
    return _MESSAGES["done_header"][lang] + "\n" + "\n".join(lines)


def create_gemini_client(cfg: Settings = default_settings) -> genai.Client:
    """Create the Google GenAI client pinned to the v1beta API (CodeMZ requirement)."""
    if not cfg.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
    return genai.Client(
        api_key=cfg.gemini_api_key,
        http_options=types.HttpOptions(api_version=cfg.gemini_api_version),
    )


class ShoppingAgent:
    """Gemini-powered agent. One instance serves all customers concurrently."""

    def __init__(
        self,
        client: Any = None,
        cfg: Settings = default_settings,
        executor: Optional[ToolExecutor] = None,
        sessions: Optional[SessionManager] = None,
    ) -> None:
        self.cfg = cfg
        self.client = client if client is not None else create_gemini_client(cfg)
        self.executor = executor or ToolExecutor()
        self.sessions = sessions or SessionManager()
        self.config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=cfg.gemini_temperature,
            tools=[types.Tool(function_declarations=FUNCTION_DECLARATIONS)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.AUTO)
            ),
        )

    # -- public API ---------------------------------------------------------

    @property
    def customer_sessions(self) -> dict[str, CustomerSession]:
        return self.sessions.customer_sessions

    def reset_customer(self, customer_id: str) -> None:
        self.sessions.reset(customer_id)

    def handle_message(self, customer_id: str, text: str, phone: Optional[str] = None) -> AgentReply:
        """Process one customer message end-to-end and return the final reply.

        Messages of the same customer are serialised by a per-session lock;
        different customers run in parallel.
        """
        text = (text or "").strip()
        lang = detect_language(text)
        if not text:
            return AgentReply(text="" if lang == "en" else "")
        session = self.sessions.get(customer_id, phone)
        with session.lock:
            session.last_active = time.time()
            reply = self._run_turn(session, text, lang)
        logger.info(
            "turn customer=%s rounds=%d tools=%s reason=%s",
            _mask(customer_id), reply.model_rounds,
            [f"{c.name}:{'ok' if c.success else c.result.get('error_type')}" for c in reply.tool_calls],
            reply.stopped_reason,
        )
        return reply

    # -- internals ----------------------------------------------------------

    def _config_for(self, lang: str) -> types.GenerateContentConfig:
        """Per-turn config: pins the reply language to the customer's latest message."""
        hint = ("\n\nTHIS TURN: the customer's latest message is in ARABIC. Reply in Arabic."
                if lang == "ar" else
                "\n\nTHIS TURN: the customer's latest message is in ENGLISH. Reply in English only.")
        return self.config.model_copy(update={"system_instruction": SYSTEM_INSTRUCTION + hint})

    def _generate(self, contents: list[types.Content], lang: str = "en") -> types.GenerateContentResponse:
        """Call Gemini, waiting out rate limits (429) and transient server errors.

        The free tier allows only a few requests per minute, and one compound
        message needs several rounds, so on 429 we wait for the delay Google
        suggests ("Please retry in 3.8s") instead of failing the customer's turn.
        """
        waited = 0.0
        attempt = 0
        while True:
            try:
                return self.client.models.generate_content(
                    model=self.cfg.gemini_model, contents=contents, config=self._config_for(lang)
                )
            except genai_errors.APIError as exc:
                code = getattr(exc, "code", None)
                attempt += 1
                if code not in (429, 500, 502, 503, 504) or attempt > 6:
                    logger.error("Gemini error %s: %s", code, str(getattr(exc, "message", ""))[:200])
                    raise
                match = re.search(r"retry in ([0-9.]+)s", str(exc))
                delay = float(match.group(1)) + 1.0 if match else min(2.0 ** attempt, 30.0)
                if waited + delay > _MAX_RETRY_WAIT_SECONDS:
                    logger.error("Gemini error %s: giving up after waiting %.0fs", code, waited)
                    raise
                logger.warning("Gemini %s (%s) — retrying in %.1fs", code,
                               "rate limit" if code == 429 else "server error", delay)
                time.sleep(delay)
                waited += delay

    def _run_turn(self, session: CustomerSession, text: str, lang: str) -> AgentReply:
        user_content = types.Content(role="user", parts=[types.Part(text=text)])
        working: list[types.Content] = list(session.history) + [user_content]
        turn_start = len(session.history)
        records: list[ToolCallRecord] = []
        executed_mutations: dict[str, dict[str, Any]] = {}
        dropped: set[int] = set()  # ids of contents not to persist (grounding retry)
        grounding_retry_used = False
        rounds = 0

        while rounds < self.cfg.max_tool_iterations:
            rounds += 1
            try:
                response = self._generate(working, lang)
            except Exception as exc:  # noqa: BLE001
                logger.error("Gemini call failed: %s", exc.__class__.__name__)
                message = _MESSAGES["model_error"][lang]
                if any(r.name in MUTATING_TOOLS for r in records):
                    message += "\n\n" + _summarize_mutations(records, lang)
                return AgentReply(message, records, rounds, "model_error")

            candidate = response.candidates[0] if response.candidates else None
            model_content = candidate.content if candidate and candidate.content else None
            calls = response.function_calls or []

            if not calls:
                reply_text = (response.text or "").strip() if model_content else ""
                if not reply_text:
                    reply_text = _MESSAGES["max_iterations"][lang] + "\n\n" + _summarize_mutations(records, lang)
                    self._persist(session, working, turn_start, dropped, reply_text)
                    return AgentReply(reply_text, records, rounds, "empty_response")

                ungrounded = find_ungrounded_claims(reply_text, evidence_from_contents(working), text)
                if ungrounded and not grounding_retry_used and rounds < self.cfg.max_tool_iterations:
                    grounding_retry_used = True
                    logger.warning("ungrounded figures in draft reply: %s -> asking model to rewrite", ungrounded)
                    draft = model_content
                    correction = types.Content(role="user", parts=[types.Part(text=(
                        "[SYSTEM CHECK — not from the customer] Your draft reply mentions values that do not appear "
                        f"in any tool result: {', '.join(ungrounded)}. Rewrite the reply using only values returned "
                        "by tools (call a tool if you need to verify). Do not mention this check."
                    ))])
                    working += [draft, correction]
                    dropped.update({id(draft), id(correction)})
                    continue
                if ungrounded:
                    logger.warning("reply still contains unverified figures: %s", ungrounded)

                self._persist(session, working, turn_start, dropped, reply_text, model_content)
                return AgentReply(reply_text, records, rounds, "completed", ungrounded)

            # The model asked for one or more tools: run them in order.
            working.append(model_content)
            response_parts: list[types.Part] = []
            for call in calls:
                args = dict(call.args or {})
                key = f"{call.name}:{json.dumps(args, sort_keys=True, default=str)}"
                if call.name in MUTATING_TOOLS and key in executed_mutations:
                    result = {
                        **executed_mutations[key],
                        "duplicate_call_suppressed": True,
                        "note": "This identical action already ran in this turn; it was NOT executed again.",
                    }
                else:
                    result = self.executor.execute(call.name, args, session)
                    if call.name in MUTATING_TOOLS and result.get("success"):
                        executed_mutations[key] = result
                records.append(ToolCallRecord(call.name, args, result))
                logger.info("tool %s args=%s -> %s", call.name, _safe_args(args),
                            "ok" if result.get("success") else result.get("error_type"))
                response_parts.append(types.Part.from_function_response(name=call.name, response=result))
            working.append(types.Content(role="user", parts=response_parts))

        # Safety bound reached: report factually what happened (from tool results only).
        message = _MESSAGES["max_iterations"][lang] + "\n\n" + _summarize_mutations(records, lang)
        self._persist(session, working, turn_start, dropped, message)
        return AgentReply(message, records, rounds, "max_iterations")

    def _persist(self, session: CustomerSession, working: list[types.Content], turn_start: int,
                 dropped: set[int], reply_text: str, model_content: Optional[types.Content] = None) -> None:
        """Save the turn into the customer's memory, trimmed to the configured length."""
        turn = [c for c in working[turn_start:] if id(c) not in dropped]
        final = types.Content(role="model", parts=[types.Part(text=reply_text)])
        session.history = _trim_history(session.history + turn + [final], self.cfg.max_history_turns)


def _is_user_text(content: types.Content) -> bool:
    return content.role == "user" and any(p.text for p in (content.parts or [])) and not any(
        p.function_response for p in (content.parts or [])
    )


def _trim_history(history: list[types.Content], max_turns: int) -> list[types.Content]:
    """Keep the last ``max_turns`` user turns, cutting only at user-text boundaries
    so function-call / function-response pairs are never split."""
    starts = [i for i, c in enumerate(history) if _is_user_text(c)]
    if len(starts) <= max_turns:
        return history
    return history[starts[-max_turns]:]


def _mask(customer_id: str) -> str:
    """Mask phone numbers in logs (privacy)."""
    return customer_id if len(customer_id) <= 6 else f"{customer_id[:3]}***{customer_id[-3:]}"


def _safe_args(args: dict[str, Any]) -> dict[str, Any]:
    return {k: ("<address>" if k == "shipping_address" else v) for k, v in args.items()}
