# Example — GUI agent drafting a Gmail message

Prerequisites:

* macOS with Accessibility + Screen Recording permissions for your
  Python interpreter
* `uv pip install '.[gui]'` (mss, pynput, playwright; pyobjc on Mac)
* Chrome already signed in to Gmail (the agent does not handle login)

## Run

```python
import asyncio
from aether.__main__ import Kernel
from aether.kernel.gui_agent_loop import GUIAgentLoop

async def main():
    kernel = Kernel()
    await kernel.boot()
    loop = GUIAgentLoop(
        kernel.substrate, kernel.bus, min_trust="experimental"
    )
    result = await loop.run(
        task="Open Compose, draft an email to alice@example.com saying 'hi'",
        allowed_apps=("Google Chrome",),
        shadow=False,
    )
    print(result)

asyncio.run(main())
```

## Expected flow

1. **screen-capture** grabs the current screen
2. **a11y-tree** snapshots Chrome's a11y tree
3. Loop searches for "Compose" → finds button → clicks (free!)
4. After 300ms settle, snapshot tree again, find "Recipients" input
5. Type recipient via **input-injection**
6. Type subject + body
7. Find "Send" button, click

If the a11y tree doesn't expose the right labels (e.g. Gmail's Compose
button has aria-label="Compose"), the loop falls back to `local-vlm`
which describes the screen via Qwen2.5-VL.

## Cost transparency

Run with `--audit-tail` afterward:

```bash
.venv/bin/python -m aether audit-tail -n 50
```

You can read off each `gui_agent_loop / start`, `snapshot`, `click`
etc., and tally up the spend. Expected order of magnitude on a clean
Gmail compose with a11y working: **$0.00** (no VLM call needed).

## What this demo intentionally does NOT do

* Doesn't sign in to Gmail (requires password — agent refuses input on
  password fields by hardcoded rule)
* Doesn't bypass the shadow-mode confirmation on first execution
* Doesn't fall through to a cloud VLM unless you install one explicitly
