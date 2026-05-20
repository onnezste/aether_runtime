"""Local VLM plugin — wraps Ollama vision models (Qwen2.5-VL, Llava etc).

Registers as VisionModel:1.0 with a single `analyze(image, task)` method
that returns {"text": "<description>", "confidence": float}.
"""
from __future__ import annotations

import base64
from typing import Any

import httpx


DEFAULT_MODEL = "qwen2.5-vl:7b"
DEFAULT_BASE = "http://localhost:11434"


class LocalVLMPlugin:
    name = "local-vlm"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.base_url = DEFAULT_BASE
        self.default_model = DEFAULT_MODEL

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        self.base_url = kernel.get_config("vlm.base_url", DEFAULT_BASE)
        self.default_model = kernel.get_config("vlm.default_model", DEFAULT_MODEL)
        kernel.register_capability(
            "VisionModel",
            "1.0.0",
            self,
            provides=["analyze"],
            trust_level="experimental",
        )
        kernel.log("info", "local_vlm.registered",
                   base_url=self.base_url, default_model=self.default_model)

    async def analyze(
        self,
        image: bytes,
        task: str = "describe the screen",
        model: str | None = None,
    ) -> dict[str, Any]:
        chosen = model or self.default_model
        if not image:
            return {"text": "", "confidence": 0.0, "model": chosen}

        b64 = base64.b64encode(image).decode("ascii")
        payload = {
            "model": chosen,
            "messages": [
                {
                    "role": "user",
                    "content": task,
                    "images": [b64],
                }
            ],
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=180.0) as c:
                resp = await c.post("/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as e:
            if self.kernel is not None:
                self.kernel.audit("analyze_failed", model=chosen, error=str(e))
            return {"text": f"[VLM error: {e}]", "confidence": 0.0, "model": chosen}

        text = (data.get("message") or {}).get("content", "")
        if self.kernel is not None:
            self.kernel.audit("analyze", model=chosen, image_bytes=len(image), chars=len(text))
        return {"text": text, "confidence": 0.7 if text else 0.0, "model": chosen}


def create_plugin() -> LocalVLMPlugin:
    return LocalVLMPlugin()
