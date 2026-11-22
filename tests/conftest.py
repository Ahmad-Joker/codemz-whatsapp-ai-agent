"""Shared fixtures.

* The REAL FastAPI backend runs in a background uvicorn thread on a free port,
  backed by a temporary SQLite file (never the submission ``ecommerce.db``).
* Each test gets a freshly reset + seeded database.
* Gemini is replaced by a scripted fake that returns genuine
  ``google.genai.types`` responses, so the agent's real loop, real tools and
  real backend are exercised end to end without network access.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parent.parent
_TMP_DIR = tempfile.mkdtemp(prefix="codemz_test_")
os.environ["ECOMMERCE_DB_PATH"] = os.path.join(_TMP_DIR, "test_ecommerce.db")
os.environ.setdefault("GEMINI_API_KEY", "")

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

import requests  # noqa: E402
import uvicorn  # noqa: E402
from google.genai import types  # noqa: E402

import database  # noqa: E402  (backend module)
import main as backend_main  # noqa: E402  (backend module)
import models  # noqa: E402
import seed_data  # noqa: E402
import tools  # noqa: E402

assert database.DB_PATH == os.environ["ECOMMERCE_DB_PATH"], "tests must never use the real database"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def backend_url() -> str:
    port = _free_port()
    config = uvicorn.Config(backend_main.app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if requests.get(f"{url}/health", timeout=0.5).ok:
                break
        except requests.RequestException:
            time.sleep(0.05)
    else:
        raise RuntimeError("test backend did not start")
    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture()
def api(backend_url: str) -> str:
    """Fresh, seeded database + tools pointed at the test backend."""
    database.engine.dispose()
    models.Base.metadata.drop_all(bind=database.engine)
    seed_data.seed()
    tools.configure(base_url=backend_url, timeout=10)
    return backend_url


def product(api_url: str, product_id: int) -> dict[str, Any]:
    return requests.get(f"{api_url}/products/{product_id}", timeout=5).json()


# Seeded catalog (backend/seed_data.py)
KEYBOARD, MOUSE, MONITOR, CABLE, STAND, HEADPHONES, SPEAKER = range(1, 8)


# ---------------------------------------------------------------------------
# Fake Gemini
# ---------------------------------------------------------------------------

def fc(*calls: tuple[str, dict[str, Any]]) -> types.GenerateContentResponse:
    """A model response that requests one or more function calls."""
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model",
        parts=[types.Part(function_call=types.FunctionCall(name=name, args=args)) for name, args in calls],
    ))])


def text(reply: str) -> types.GenerateContentResponse:
    """A final text response."""
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(text=reply)]
    ))])


def last_results(contents: list[types.Content]) -> list[tuple[str, dict[str, Any]]]:
    """Function responses contained in the most recent content."""
    last = contents[-1]
    return [(p.function_response.name, p.function_response.response)
            for p in (last.parts or []) if p.function_response is not None]


class FakeModels:
    def __init__(self, policy: Callable[[list[types.Content], int], types.GenerateContentResponse]):
        self.policy = policy
        self.calls: list[list[types.Content]] = []
        self.configs: list[Any] = []

    def generate_content(self, *, model: str, contents: list[types.Content], config: Any):
        self.calls.append(list(contents))
        self.configs.append(config)
        return self.policy(list(contents), len(self.calls))


class FakeGeminiClient:
    """Stands in for ``genai.Client``: only ``client.models.generate_content`` is used."""

    def __init__(self, policy):
        self.models = FakeModels(policy)


def scripted(*responses: types.GenerateContentResponse):
    """Policy returning the given responses in order."""
    queue = list(responses)

    def policy(_contents, n):
        return queue[min(n, len(queue)) - 1]

    return policy
