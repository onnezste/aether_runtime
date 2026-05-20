# GUI Agent — first-class implementation (Phase 2)

The GUI agent loop is intentionally separate from the text agent loop.
It uses a perceive → plan → validate → execute → settle cycle and
prefers cheap structured perception (a11y trees, browser DOM) over
expensive vision-language model calls.

## Capability stack

```
GUIAgentLoop
├── ScreenCapture:1.0   ← plugins/screen-capture (mss)
├── A11yTree:1.0        ← plugins/a11y-tree (pyobjc / pywinauto / AT-SPI)
├── InputInject:1.0     ← plugins/input-injection (pynput)
├── Browser:1.0         ← plugins/browser-control (Playwright DOM)
└── VisionModel:1.0     ← plugins/local-vlm (Ollama Qwen2.5-VL)
```

`GUIAgentLoop.run(task, allowed_apps=, shadow=)` runs the loop until a
plan yields `{"action": {"type": "done"}}` or the step cap (50) is hit.

## Plan priority (§8.5.2)

```
1. a11y tree → search labels/titles → SAFE click action  [free]
2. local-vlm + screenshot                                 [free, local GPU]
3. cloud VLM (NOT shipped in dev)                         [$0.005-0.024/step]
```

The kernel never falls through to cloud VLM unless the operator
explicitly configures a cloud model plugin AND the local pipeline can't
plan.

## Hardcoded safety rules (policy_guard.ActionValidator)

1. **Password fields**: when caller signals `focus_field_is_password=True`,
   any `{"type": "input"}` action is BLOCKED.
2. **Dangerous keywords**: `purchase`, `payment`, `transfer`, `delete`,
   `uninstall`, `format`, `destroy`, `wipe`, `kill`, `drop ` in a serialized
   action → REQUIRES_CONFIRMATION.
3. **Sensitive page types**: `banking`, `payment`, `email_settings`,
   `password_reset` (set by the perceiver) → REQUIRES_CONFIRMATION.
4. **App whitelist**: if `allowed_apps` is non-empty, BLOCK any action
   targeting an app not on the list.
5. **Shadow mode (`shadow=True`)**: first execution of a never-seen task
   is REQUIRES_CONFIRMATION (no input is injected; loop exits).

## Cost model (calculated from §11.2.2)

The DOM-first strategy beats vision-only by ~10× on browser tasks:

| Task                | Steps | DOM path     | a11y path  | Vision (Sonnet) |
|---------------------|-------|--------------|------------|-----------------|
| Login w/ 2FA        | 6-10  | $0.01-$0.03  | $0.03-$0.06| $0.08-$0.15     |
| Gmail send          | 8-15  | $0.02-$0.05  | $0.04-$0.08| $0.12-$0.20     |
| Heavy app workflow  | 30-60 | N/A          | $0.15-$0.40| $0.45-$0.90     |

## Native dependencies (macOS)

Install the GUI extras:

```bash
uv pip install '.[gui]'
```

The first time the loop tries to call `pynput.mouse.Controller`, macOS
prompts for **Accessibility** + **Screen Recording** permissions for
the Terminal / Python interpreter you're running. Without these the
plugins fall back to no-op stubs and the loop runs in dry-mode.

## Demo: Gmail draft (script)

```bash
# In one terminal: keep the kernel up
.venv/bin/python -m aether serve

# In another: run the demo
.venv/bin/python - <<'PY'
import asyncio
from aether.__main__ import Kernel

async def main():
    k = Kernel()
    await k.boot()
    loop = __import__('aether.kernel.gui_agent_loop', fromlist=['*']).GUIAgentLoop(
        k.substrate, k.bus, min_trust="experimental"
    )
    result = await loop.run(
        "Open Gmail, write a one-line email to alice@example.com",
        allowed_apps=("Google Chrome", "Safari"),
        shadow=False,
    )
    print(result)

asyncio.run(main())
PY
```

## What is intentionally NOT shipped

* Cloud VL model connector (Claude / GPT vision). Costs money; ship it
  as a separate plugin in the operator's deployment if needed.
* OCR / credit-card-detection pre-flight on screenshots. Hook is there
  (`policy_guard.scrub_credentials`) but the OCR side is left to a
  separate optional plugin.
* macOS TCC permission auto-grant. Cannot be automated; user must allow
  Accessibility & Screen Recording for the running Python binary.
