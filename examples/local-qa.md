# Example — local Q&A with Ollama

Prerequisites:

* Ollama running locally (`ollama serve`)
* At least one chat model pulled (`ollama pull qwen3:8b` or any other)

Run a one-shot query:

```bash
.venv/bin/python -m aether run --message "What is the capital of France?" --session demo
```

Expected:

```
Paris is the capital of France.
```

Audit trail:

```bash
.venv/bin/python -m aether audit-tail -n 10
```

You should see at minimum:

* `agent_loop / intake`
* `ollama-model / complete`
* `agent_loop / respond`

## Use a different model

```bash
AETHER_DATA_DIR=/tmp/aether-demo \
.venv/bin/python -c "
import asyncio
from aether.__main__ import Kernel

async def main():
    k = Kernel(config={'ollama.default_model': 'llama3:8b'})
    await k.boot()
    await k.session_runtime.submit('demo', 'msg', {'text': 'hi'})
    await k.session_runtime.wait_idle(timeout=120)
    msgs = await k.substrate.load_messages('demo')
    print(msgs[-1]['content'])

asyncio.run(main())
"
```
