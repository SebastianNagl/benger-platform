"""Recorded provider responses and the aiohttp fake that serves them.

``fixtures/provider_reasoning/`` holds response bodies in each provider's
documented wire shape. The aiohttp-based services (custom OpenAI-compatible
endpoints, DeepInfra, Grok) post with ``aiohttp.ClientSession``;
``patched_http`` replaces it with a session that answers every post with the
body a test serves. The ``fake_http`` fixture in ``conftest.py`` wraps it.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import pathlib
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "provider_reasoning"


def recorded_response(name: str) -> dict:
    """The recorded body ``fixtures/provider_reasoning/<name>.json``."""
    body = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body.pop("_source", None)
    return body


class FakeStream:
    def __init__(self, raw: bytes):
        self._raw = raw

    async def iter_chunked(self, n):
        yield self._raw


class FakeResponse:
    def __init__(self, body: dict):
        self.status = 200
        self.content_length = None
        self._raw = json.dumps(body).encode("utf-8")
        self.content = FakeStream(self._raw)

    def raise_for_status(self):
        return None

    async def json(self):
        return json.loads(self._raw)

    async def text(self):
        return self._raw.decode("utf-8")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    body: ClassVar[dict] = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, *args, **kwargs):
        return FakeResponse(type(self).body)


@contextlib.contextmanager
def patched_http(monkeypatch: Any) -> Iterator[Callable[[dict], type]]:
    """Serve a body to every aiohttp-based service; yields the setter."""
    import url_guard

    monkeypatch.setattr(url_guard, "resolve_and_validate", lambda u, **k: (u, ["203.0.113.7"]))
    monkeypatch.setattr(url_guard, "pinned_connector", lambda ips: None)

    def _serve(body: dict) -> type:
        FakeSession.body = body
        return FakeSession

    # The three services share one aiohttp module, so this is one attribute.
    # Patch it through the test's monkeypatch, not unittest.mock: a test that
    # also monkeypatches ClientSession then gets every change undone in one
    # last-in-first-out stack. With a separate mock patcher the fixture
    # restored the real class first and monkeypatch then put back the fake it
    # had saved, which broke every later test using real aiohttp.
    for name in ("openai_compatible_service", "deepinfra_service", "grok_service"):
        module = importlib.import_module(f"ai_services.{name}")
        monkeypatch.setattr(module.aiohttp, "ClientSession", FakeSession)
    yield _serve


def custom_service() -> Any:
    """A custom OpenAI-compatible endpoint (vLLM behind GPUStack)."""
    from ai_services.openai_compatible_service import OpenAICompatibleService

    return OpenAICompatibleService(
        base_url="https://gpustack.example.org/v1",
        api_key="ck-test",
        endpoint_model_name="qwen3-4b-instruct-2507",
    )
