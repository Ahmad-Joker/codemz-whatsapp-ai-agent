"""Centralized configuration, loaded once from environment variables / ``.env``.

Every tunable of the system lives here so no module reads ``os.environ``
directly. Secrets (the Gemini API key) are never logged or echoed.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}") from exc


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [part.strip() for part in raw.split(",") if part.strip()]


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    # --- Gemini (REASONER) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_api_version: str = "v1beta"  # mandated by the CodeMZ specification
    gemini_temperature: float = 0.2
    max_tool_iterations: int = 12  # safety bound on model<->tool round trips per message
    max_history_turns: int = 20  # user turns kept in each customer's memory

    # --- Backend (TOOLS -> BACKEND) ---
    backend_url: str = "http://127.0.0.1:8000"
    http_timeout: float = 10.0

    # --- WhatsApp (INGRESS) ---
    whatsapp_session_db: str = "whatsapp_session.sqlite3"
    whatsapp_qr_png: str = "whatsapp_qr.png"
    allowed_numbers: list[str] = field(default_factory=list)  # empty = everyone
    reply_in_groups: bool = False
    worker_threads: int = 4

    log_level: str = "INFO"

    @property
    def has_gemini_key(self) -> bool:
        return bool(self.gemini_api_key)


def load_settings() -> Settings:
    """Build :class:`Settings` from the current environment."""
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "",
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        gemini_api_version=os.getenv("GEMINI_API_VERSION", "v1beta"),
        gemini_temperature=_float("GEMINI_TEMPERATURE", 0.2),
        max_tool_iterations=max(1, _int("MAX_TOOL_ITERATIONS", 12)),
        max_history_turns=max(1, _int("MAX_HISTORY_TURNS", 20)),
        backend_url=os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/"),
        http_timeout=_float("HTTP_TIMEOUT", 10.0),
        whatsapp_session_db=os.getenv("WHATSAPP_SESSION_DB", "whatsapp_session.sqlite3"),
        whatsapp_qr_png=os.getenv("WHATSAPP_QR_PNG", "whatsapp_qr.png"),
        allowed_numbers=[n.lstrip("+") for n in _list("ALLOWED_NUMBERS")],
        reply_in_groups=_bool("REPLY_IN_GROUPS", False),
        worker_threads=max(1, _int("WORKER_THREADS", 4)),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


settings = load_settings()


def setup_logging(level: str | None = None) -> None:
    """Configure structured, single-line log records for the whole app."""
    logging.basicConfig(
        level=getattr(logging, (level or settings.log_level), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    # Third-party libraries are noisy at INFO.
    for noisy in ("httpx", "urllib3", "google_genai", "google.genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
