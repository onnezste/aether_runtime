"""Ollama plugin fallback path test:
   /api/chat → 404 → fall back to /api/generate."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest


REPO = Path(__file__).resolve().parents[1]


def _load_plugin():
    """Import the ollama_model module under its plugin namespace prefix."""
    spec = importlib.util.spec_from_file_location(
        "aether_plugin.ollama_model_test",
        REPO / "plugins" / "ollama-model" / "src" / "ollama_model.py",
    )
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["aether_plugin.ollama_model_test"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_messages_to_prompt_concatenates() -> None:
    mod = _load_plugin()
    prompt = mod._messages_to_prompt([
        {"role": "system", "content": "you are helpful"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "again"},
    ])
    assert "[System]" in prompt
    assert "[User]\nhi" in prompt
    assert "[Assistant]\nhello" in prompt
    assert prompt.rstrip().endswith("[Assistant]")  # ends with cue for the model


async def test_complete_falls_back_to_generate_on_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When /api/chat returns 404, /api/generate is tried and its output used."""
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status_code = status
            self._body = body

        def json(self) -> dict:
            return self._body

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    "x", request=None, response=self,  # type: ignore[arg-type]
                )

    posts: list[tuple[str, dict]] = []

    class _AsyncClient:
        def __init__(self, **kw) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url: str, json: dict):
            posts.append((url, json))
            if url == "/api/chat":
                return _Resp(404, {})
            if url == "/api/generate":
                return _Resp(200, {"response": "fallback works"})
            return _Resp(500, {})

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)

    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "weirdmodel:e2b"

    out = await plugin.complete(messages=[{"role": "user", "content": "ping"}])
    assert out["content"] == "fallback works"
    assert out["tool_calls"] == []
    # Verify both endpoints were tried in order
    assert posts[0][0] == "/api/chat"
    assert posts[1][0] == "/api/generate"


async def test_complete_keeps_chat_path_when_200(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat endpoint is the preferred path when it works."""
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status_code = status
            self._body = body
        def json(self): return self._body
        def raise_for_status(self): pass

    class _AsyncClient:
        def __init__(self, **kw) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json):
            if url == "/api/chat":
                return _Resp(200, {"message": {"content": "chat works"}})
            raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)
    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "qwen2.5:3b"

    out = await plugin.complete(messages=[{"role": "user", "content": "ping"}])
    assert out["content"] == "chat works"


async def test_complete_drops_tools_on_404_and_retries_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 1 with tools → 404 → Tier 2 without tools → 200.

    This is the path triggered by chat-capable models that don't support
    tool calling (e.g. gemma4:e2b on the user's box).
    """
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status_code = status
            self._body = body
        def json(self): return self._body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    "x", request=None, response=self,  # type: ignore[arg-type]
                )

    posts: list[tuple[str, dict]] = []

    class _AsyncClient:
        def __init__(self, **kw) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url: str, json: dict):
            posts.append((url, dict(json)))
            if url == "/api/chat":
                # First call has tools → 404; second call without tools → 200
                if "tools" in json:
                    return _Resp(404, {})
                return _Resp(200, {"message": {"content": "no-tools works"}})
            return _Resp(500, {})

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)
    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "gemma4:e2b"

    out = await plugin.complete(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "X.y"}}],
    )
    assert out["content"] == "no-tools works"
    assert len(posts) == 2
    assert "tools" in posts[0][1]
    assert "tools" not in posts[1][1]


async def test_complete_falls_all_the_way_through_to_generate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 1 (with tools) 404 → Tier 2 (no tools) 404 → Tier 3 generate 200."""
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status_code = status
            self._body = body
        def json(self): return self._body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    "x", request=None, response=self,  # type: ignore[arg-type]
                )

    posts: list[str] = []

    class _AsyncClient:
        def __init__(self, **kw) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url: str, json: dict):
            posts.append(url)
            if url == "/api/chat":
                return _Resp(404, {})
            if url == "/api/generate":
                return _Resp(200, {"response": "generate works"})
            return _Resp(500, {})

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)
    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "weirdmodel:base"

    out = await plugin.complete(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "X.y"}}],
    )
    assert out["content"] == "generate works"
    assert posts == ["/api/chat", "/api/chat", "/api/generate"]


async def test_explicit_model_404_falls_back_to_default_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Router picked a model the user didn't pull → all 3 tiers 404 →
    retry with default_model and succeed."""
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status_code = status
            self._body = body
        def json(self): return self._body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    "x", request=None, response=self,  # type: ignore[arg-type]
                )

    posts: list[tuple[str, str]] = []  # (url, model)

    class _AsyncClient:
        def __init__(self, **kw) -> None: ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url: str, json: dict):
            posts.append((url, json["model"]))
            # Pretend the explicit model doesn't exist (404 everywhere);
            # default model serves chat fine.
            if json["model"] == "qwen3:8b":
                return _Resp(404, {})
            if json["model"] == "gemma4:e2b" and url == "/api/chat":
                # Tier 1 with tools 404 (no tool support), Tier 2 200
                if "tools" in json:
                    return _Resp(404, {})
                return _Resp(200, {"message": {"content": "default model works"}})
            return _Resp(500, {})

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)
    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "gemma4:e2b"

    out = await plugin.complete(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "X.y"}}],
        model="qwen3:8b",  # router's bogus pick
    )
    assert out["content"] == "default model works"
    # Verify it tried qwen3:8b across tiers, then switched to gemma4:e2b
    models_tried = [m for _u, m in posts]
    assert models_tried.count("qwen3:8b") >= 2
    assert "gemma4:e2b" in models_tried


async def test_default_model_404_does_not_retry_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the EXPLICIT model is the default, don't recurse — give up cleanly."""
    mod = _load_plugin()

    class _Resp:
        def __init__(self, status, body):
            self.status_code = status
            self._body = body
        def json(self): return self._body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("x", request=None, response=self)  # type: ignore[arg-type]

    posts: list[str] = []

    class _AsyncClient:
        def __init__(self, **kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json):
            posts.append(url)
            return _Resp(404, {})  # everything 404s

    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)
    plugin = mod.OllamaPlugin()
    plugin.base_url = "http://localhost:11434"
    plugin.default_model = "broken:model"

    out = await plugin.complete(
        messages=[{"role": "user", "content": "hi"}],
    )
    # Should be an Ollama error string, not infinite recursion
    assert out["content"].startswith("[Ollama error")
    # 2 calls (chat without tools, then generate) — no Tier 1 because no tools passed,
    # and no recursive retry because explicit model already equals default model
    assert len(posts) == 2
    assert posts == ["/api/chat", "/api/generate"]
