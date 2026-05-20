# Example — Telegram end-to-end

Prerequisites:

* A Telegram bot token (chat with `@BotFather`)
* Ollama running with a chat model
* Network access to `api.telegram.org`

## Run

```bash
export TELEGRAM_BOT_TOKEN="123456:abc...."
.venv/bin/python -m aether serve
```

The telegram-channel plugin will spawn as a subprocess, register as
`MessageChannel:1.0`, and start polling. Send a message to your bot
from Telegram; the agent loop will reply.

## What happens internally

```
Telegram getUpdates
    └─ telegram-channel (OOP plugin)
        └─ notifications/incoming_message ──→ kernel mcp_client reader
            └─ SessionRuntime.submit("tg:<chat_id>", "msg", payload)
                └─ AgentLoop.process
                    └─ Model.complete (ollama-model)
                    └─ MessageChannel.send → sendMessage tool call
```

The audit log captures every step:

```bash
.venv/bin/python -m aether audit-tail -n 30
```

## Stop the kernel

The `serve` command runs until SIGINT. Press Ctrl-C; the kernel exits
hard (no graceful shutdown — crash-only is fine here because all state
is durably in WAL).
