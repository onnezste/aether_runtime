"""Aether 6-layer microkernel.

Layer order (lower layers MUST NOT call upward):
    L0 substrate      - I/O primitives (SQLite WAL, HTTP, subprocess, crypto, log)
    L1 plugin         - discovery, signature verification, lifecycle
    L2 capability_bus - service discovery, version negotiation, trust filtering
    L3 session_runtime - per-session lanes, queues, checkpoints
    L4 agent_loop     - one inference iteration (text + GUI variants)
    + policy_guard    - cross-cutting safety, budget, audit
    + kernel_api      - cross-cutting 12-method facade for in-process plugins
"""
