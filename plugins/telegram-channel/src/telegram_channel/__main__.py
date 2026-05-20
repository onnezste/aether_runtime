"""Telegram MCP server.

Exposes two tools:
    - send_message(chat_id, text)
    - send_photo(chat_id, photo_url, caption)

Polls Telegram's getUpdates API and emits `notifications/incoming_message`
to the kernel for each new message.

Designed to run as an out-of-process Aether plugin via stdio MCP. Does
NOT depend on the official MCP SDK; uses the same minimal JSON-RPC
protocol that filesystem-mcp uses.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any


JSON_RPC = "2.0"
MCP_PROTO = "2024-11-05"

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
API_BASE = f"https://api.telegram.org/bot{TOKEN}"


TOOLS = [
    {
        "name": "send_message",
        "description": "Send a text message to a Telegram chat",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": ["integer", "string"]},
                "text": {"type": "string"},
            },
            "required": ["chat_id", "text"],
        },
    },
    {
        "name": "send_photo",
        "description": "Send a photo URL to a Telegram chat",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": ["integer", "string"]},
                "photo_url": {"type": "string"},
                "caption": {"type": "string"},
            },
            "required": ["chat_id", "photo_url"],
        },
    },
]


def _http_post(method: str, params: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    data = urllib.parse.urlencode(params).encode("utf-8")
    url = f"{API_BASE}/{method}"
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _http_get(method: str, params: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    url = f"{API_BASE}/{method}?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _dispatch_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if not TOKEN:
        return _text_result("TELEGRAM_BOT_TOKEN not set", is_error=True)
    try:
        if name == "send_message":
            res = _http_post("sendMessage", {
                "chat_id": args["chat_id"],
                "text": args["text"],
            })
            return _text_result(json.dumps(res, ensure_ascii=False))
        if name == "send_photo":
            res = _http_post("sendPhoto", {
                "chat_id": args["chat_id"],
                "photo": args["photo_url"],
                "caption": args.get("caption", ""),
            })
            return _text_result(json.dumps(res, ensure_ascii=False))
        return _text_result(f"unknown tool: {name}", is_error=True)
    except Exception as e:
        return _text_result(f"{type(e).__name__}: {e}", is_error=True)


# --- polling thread emits notifications/incoming_message ---------------


_polling_stop = threading.Event()


def _poll_updates_loop() -> None:
    if not TOKEN:
        return
    offset: int | None = None
    while not _polling_stop.is_set():
        try:
            params: dict[str, Any] = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset
            resp = _http_get("getUpdates", params, timeout=30)
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message")
                if not msg:
                    continue
                payload = {
                    "channel": "telegram",
                    "chat_id": msg["chat"]["id"],
                    "user_id": msg["from"]["id"],
                    "user_name": msg["from"].get("first_name", ""),
                    "text": msg.get("text", ""),
                    "ts": msg.get("date", 0),
                }
                _send({
                    "jsonrpc": JSON_RPC,
                    "method": "notifications/incoming_message",
                    "params": payload,
                })
        except Exception:
            # Telegram API hiccup; backoff briefly
            time.sleep(2)


def _handle(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method", "")
    rid = msg.get("id")
    if method == "initialize":
        # Start polling thread once we're handshook
        global _poller
        try:
            _poller
        except NameError:
            pass
        # Start a single poller (daemon=True so SIGKILL parent kills us)
        t = threading.Thread(target=_poll_updates_loop, daemon=True)
        t.start()
        return {
            "jsonrpc": JSON_RPC,
            "id": rid,
            "result": {
                "protocolVersion": MCP_PROTO,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "telegram-channel", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": JSON_RPC, "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params", {})
        return {
            "jsonrpc": JSON_RPC,
            "id": rid,
            "result": _dispatch_tool(params.get("name", ""), params.get("arguments", {})),
        }
    if method.startswith("notifications/"):
        return None
    return {
        "jsonrpc": JSON_RPC,
        "id": rid,
        "error": {"code": -32601, "message": f"unknown method: {method}"},
    }


def main() -> None:
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = _handle(msg)
        if resp is not None:
            _send(resp)


if __name__ == "__main__":
    main()
