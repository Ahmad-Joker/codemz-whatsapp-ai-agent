"""Interactive terminal simulator: chat with the real agent without WhatsApp.

It uses exactly the same ShoppingAgent, Gemini client, tools and backend as
``bot.py`` — only the transport (keyboard instead of WhatsApp) differs.

Usage::

    python simulate_chat.py                         # interactive, customer "test_customer_001"
    python simulate_chat.py --customer 201001234567 # pretend to be another number
    python simulate_chat.py --show-tools            # print every tool call and its result
    python simulate_chat.py -m "Show me keyboards"  # one-shot (scriptable) mode

In-chat commands: /exit, /quit, /reset (clear memory), /tools (toggle tool trace),
/customer <id> (switch customer — useful to demo session isolation).
"""

from __future__ import annotations

import argparse
import json
import sys

import requests

import tools
from config import settings, setup_logging


def _configure_console() -> None:
    """Make Arabic text print correctly on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _check_backend() -> bool:
    try:
        requests.get(f"{tools.get_backend_url()}/health", timeout=3).raise_for_status()
        return True
    except requests.RequestException:
        return False


def _print_trace(reply) -> None:
    for i, call in enumerate(reply.tool_calls, 1):
        status = "OK " if call.success else "ERR"
        result = json.dumps(call.result, ensure_ascii=False)
        if len(result) > 400:
            result = result[:400] + "..."
        print(f"   [{i}] {status} {call.name}({json.dumps(call.args, ensure_ascii=False)})\n       -> {result}")
    print(f"   (model rounds: {reply.model_rounds}, stop: {reply.stopped_reason})")


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = argparse.ArgumentParser(description="Chat with the CodeMZ WhatsApp agent in the terminal.")
    parser.add_argument("--customer", default="test_customer_001", help="Customer ID (acts as the WhatsApp number)")
    parser.add_argument("--show-tools", action="store_true", help="Print every tool call and its result")
    parser.add_argument("-m", "--message", action="append", help="Send this message non-interactively (repeatable)")
    parser.add_argument("--backend", default=None, help=f"Backend URL (default {settings.backend_url})")
    parser.add_argument("--verbose", action="store_true", help="Show INFO logs")
    args = parser.parse_args(argv)

    setup_logging("INFO" if args.verbose else "WARNING")
    if args.backend:
        tools.configure(base_url=args.backend)

    if not settings.has_gemini_key:
        print("ERROR: GEMINI_API_KEY is not set. Copy .env.example to .env and put your key there.")
        return 2
    if not _check_backend():
        print(f"ERROR: backend not reachable at {tools.get_backend_url()}.\n"
              "Start it first:  cd backend && uvicorn main:app --port 8000")
        return 3

    from agent import ShoppingAgent  # imported late so config errors above are reported cleanly

    try:
        agent = ShoppingAgent()
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not initialise the Gemini client: {exc}")
        return 4

    customer = args.customer
    show_tools = args.show_tools

    def send(text: str) -> None:
        reply = agent.handle_message(customer, text)
        if show_tools:
            _print_trace(reply)
        print(f"\nAgent: {reply.text}\n")

    print(f"CodeMZ Store — terminal simulator  (model {settings.gemini_model}, backend {tools.get_backend_url()})")
    print(f"Customer ID: {customer}")

    if args.message:
        for text in args.message:
            print(f"\nYou: {text}")
            send(text)
        return 0

    print("Type /exit to quit, /reset to clear memory, /tools to toggle the tool trace.\n")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return 0
        if not text:
            continue
        if text in ("/exit", "/quit"):
            print("Bye!")
            return 0
        if text == "/reset":
            agent.reset_customer(customer)
            print("(conversation memory cleared)\n")
            continue
        if text == "/tools":
            show_tools = not show_tools
            print(f"(tool trace {'on' if show_tools else 'off'})\n")
            continue
        if text.startswith("/customer"):
            parts = text.split(maxsplit=1)
            if len(parts) == 2:
                customer = parts[1].strip()
                print(f"(now chatting as customer {customer})\n")
            continue
        try:
            send(text)
        except KeyboardInterrupt:
            print("\n(interrupted)\n")


if __name__ == "__main__":
    sys.exit(main())
