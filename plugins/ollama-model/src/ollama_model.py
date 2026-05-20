"""Ollama model connector — in-process plugin.

Talks to a locally running Ollama server (http://localhost:11434).
Implements the Model:1.0 capability.
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx


DEFAULT_MODEL = "gemma4:e2b"
DEFAULT_BASE_URL = "http://localhost:11434"


class OllamaPlugin:
    name = "ollama-model"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.base_url = DEFAULT_BASE_URL
        self.default_model = DEFAULT_MODEL

    # --- lifecycle -----------------------------------------------------

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        self.base_url = kernel.get_config("ollama.base_url", DEFAULT_BASE_URL)
        self.default_model = kernel.get_config("ollama.default_model", DEFAULT_MODEL)
        # No persistent client: each request uses a context-managed client
        # so the plugin has no resources to leak when the kernel crashes.
        kernel.register_capability(
            "Model",
            "1.0.0",
            self,
            provides=["complete", "stream", "list_models"],
            trust_level="experimental",
        )
        kernel.log("info", "ollama.registered",
                   base_url=self.base_url, default_model=self.default_model)

    # --- capability surface --------------------------------------------

    async def complete(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Resilient completion.

        Tries the requested model through three tiers (chat+tools → chat → generate).
        If all three return 404 for an *explicitly requested* model (e.g. the router
        picked one the user hasn't pulled), retries one more time with the plugin's
        configured `default_model`. This guarantees a turn finishes as long as at
        least one model exists locally.
        """
        chosen = model or self.default_model
        result = await self._try_complete(chosen, messages, tools)
        if (
            chosen != self.default_model
            and result.get("content", "").startswith("[Ollama error")
        ):
            if self.kernel is not None:
                self.kernel.log(
                    "warning", "ollama.fallback_to_default_model",
                    attempted=chosen, default=self.default_model,
                    reason="explicit model 404 across all tiers",
                )
            result = await self._try_complete(self.default_model, messages, tools)
        return result

    async def _try_complete(
        self,
        chosen: str,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        """Three-tier fallback for a single model:

            1. /api/chat with `tools` field — for tool-calling-capable models
            2. /api/chat without `tools`    — for chat-only models (gemma, ...)
            3. /api/generate                 — for base models lacking a chat template

        Each downgrade only kicks in on 404 because that's how Ollama signals
        "this combination isn't supported by this model".
        """
        base_payload: dict[str, Any] = {
            "model": chosen,
            "messages": messages,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=120.0) as c:
                # Tier 1: chat + tools (if requested)
                if tools:
                    resp = await c.post(
                        "/api/chat", json={**base_payload, "tools": tools},
                    )
                    if resp.status_code != 404:
                        resp.raise_for_status()
                        return self._unpack_chat(resp.json(), chosen, messages, "chat+tools")
                    if self.kernel is not None:
                        self.kernel.log(
                            "info", "ollama.tools_unsupported", model=chosen,
                        )

                # Tier 2: chat without tools
                resp = await c.post("/api/chat", json=base_payload)
                if resp.status_code != 404:
                    resp.raise_for_status()
                    return self._unpack_chat(resp.json(), chosen, messages, "chat")
                if self.kernel is not None:
                    self.kernel.log(
                        "info", "ollama.no_chat_template", model=chosen,
                    )

                # Tier 3: generate (base models without chat template)
                return await self._complete_via_generate(c, chosen, messages)
        except httpx.HTTPError as e:
            if self.kernel is not None:
                self.kernel.audit(
                    "complete_failed", model=chosen, error=str(e), result="error",
                )
            return {"content": f"[Ollama error: {e}]"}

    def _unpack_chat(
        self,
        data: dict[str, Any],
        model: str,
        messages: list[dict[str, str]],
        endpoint_label: str,
    ) -> dict[str, Any]:
        message = data.get("message") or {}
        content = message.get("content", "")
        tool_calls = message.get("tool_calls") or []
        if self.kernel is not None:
            self.kernel.audit(
                "complete", model=model, endpoint=endpoint_label,
                message_count=len(messages),
                content_len=len(content), tool_call_count=len(tool_calls),
            )
        return {"content": content, "tool_calls": tool_calls}

    async def _complete_via_generate(
        self,
        client: httpx.AsyncClient,
        model: str,
        messages: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Fallback path for models that don't have a chat template.

        Stitches the messages into a single prompt and uses /api/generate.
        Loses some fidelity (tool-calling won't work; role boundaries are
        textual) but keeps the agent loop functional.
        """
        prompt = _messages_to_prompt(messages)
        try:
            resp = await client.post(
                "/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as e:
            if self.kernel is not None:
                self.kernel.audit(
                    "complete_failed", model=model, endpoint="generate",
                    error=str(e), result="error",
                )
            return {"content": f"[Ollama error (generate fallback): {e}]"}
        text = data.get("response", "")
        if self.kernel is not None:
            self.kernel.audit(
                "complete", model=model, endpoint="generate",
                message_count=len(messages), content_len=len(text),
            )
        return {"content": text, "tool_calls": []}

    async def stream(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
    ) -> AsyncIterator[str]:
        chosen = model or self.default_model
        payload = {"model": chosen, "messages": messages, "stream": True}
        async with httpx.AsyncClient(base_url=self.base_url, timeout=120.0) as c:
            async with c.stream("POST", "/api/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    text = (chunk.get("message") or {}).get("content", "")
                    if text:
                        yield text
                    if chunk.get("done"):
                        break

    async def list_models(self) -> list[str]:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=10.0) as c:
                resp = await c.get("/api/tags")
                resp.raise_for_status()
                return [m["name"] for m in resp.json().get("models", [])]
        except httpx.HTTPError:
            return []


def _messages_to_prompt(messages: list[dict[str, str]]) -> str:
    """Flatten chat-style messages into a single prompt string.

    Used when the model lacks a chat template and only /api/generate works.
    """
    parts: list[str] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            parts.append(f"[System]\n{content}")
        elif role == "user":
            parts.append(f"[User]\n{content}")
        elif role == "assistant":
            parts.append(f"[Assistant]\n{content}")
        elif role == "tool":
            name = m.get("name", "tool")
            parts.append(f"[Tool {name}]\n{content}")
        else:
            parts.append(content)
    parts.append("[Assistant]\n")
    return "\n\n".join(parts)


def create_plugin() -> OllamaPlugin:
    return OllamaPlugin()
