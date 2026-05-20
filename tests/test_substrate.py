"""L0 Substrate tests."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from aether.kernel.substrate import Substrate


# ---------- kv ----------

async def test_kv_roundtrip(substrate: Substrate) -> None:
    await substrate.kv_set("k1", b"hello")
    assert await substrate.kv_get("k1") == b"hello"


async def test_kv_overwrite(substrate: Substrate) -> None:
    await substrate.kv_set("k", b"a")
    await substrate.kv_set("k", b"b")
    assert await substrate.kv_get("k") == b"b"


async def test_kv_miss(substrate: Substrate) -> None:
    assert await substrate.kv_get("nope") is None


async def test_kv_delete(substrate: Substrate) -> None:
    await substrate.kv_set("k", b"v")
    await substrate.kv_delete("k")
    assert await substrate.kv_get("k") is None


# ---------- audit ----------

async def test_audit_log_writes(substrate: Substrate) -> None:
    await substrate.audit("plugin-a", "send", {"to": "abc"}, "ok")
    rows = await substrate.audit_tail()
    assert len(rows) == 1
    assert rows[0]["plugin"] == "plugin-a"
    assert rows[0]["action"] == "send"
    assert rows[0]["params"] == {"to": "abc"}


async def test_audit_tail_ordering(substrate: Substrate) -> None:
    for i in range(5):
        await substrate.audit("p", f"a{i}", {})
    rows = await substrate.audit_tail(n=3)
    # tail returns most recent first
    assert [r["action"] for r in rows] == ["a4", "a3", "a2"]


# ---------- session messages ----------

async def test_session_messages(substrate: Substrate) -> None:
    await substrate.append_message("s1", "user", "hi")
    await substrate.append_message("s1", "assistant", "hello")
    await substrate.append_message("s2", "user", "in another session")
    msgs = await substrate.load_messages("s1")
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert [m["content"] for m in msgs] == ["hi", "hello"]


# ---------- event queue ----------

async def test_event_enqueue_and_unprocessed(substrate: Substrate) -> None:
    eid = await substrate.enqueue_event("s1", {"kind": "msg", "text": "hi"})
    rows = await substrate.unprocessed_events()
    assert len(rows) == 1
    assert rows[0]["id"] == eid
    assert rows[0]["payload"] == {"kind": "msg", "text": "hi"}

    await substrate.mark_event_processed(eid)
    assert await substrate.unprocessed_events() == []


# ---------- checkpoint ----------

async def test_checkpoint_roundtrip(substrate: Substrate) -> None:
    await substrate.save_checkpoint("s1", last_event=42, state=b"opaque")
    ckpt = await substrate.load_checkpoint("s1")
    assert ckpt is not None
    assert ckpt["last_event"] == 42
    assert ckpt["state"] == b"opaque"


# ---------- plugin state ----------

async def test_plugin_state(substrate: Substrate) -> None:
    await substrate.set_plugin_state("p", "running", "1.0.0")
    info = await substrate.get_plugin_state("p")
    assert info == {**info, "state": "running", "version": "1.0.0"}


# ---------- budget ----------

async def test_acquire_budget_allows_within_cap(substrate: Substrate) -> None:
    assert await substrate.acquire_budget("tokens", 100, 1000) is True
    assert await substrate.acquire_budget("tokens", 500, 1000) is True


async def test_acquire_budget_blocks_over_cap(substrate: Substrate) -> None:
    assert await substrate.acquire_budget("tokens", 600, 1000) is True
    assert await substrate.acquire_budget("tokens", 500, 1000) is False


# ---------- crypto ----------

def test_verify_ed25519_rejects_bad_signature() -> None:
    from nacl.signing import SigningKey
    sk = SigningKey.generate()
    msg = b"hello"
    sig = sk.sign(msg).signature
    pk = bytes(sk.verify_key)
    assert Substrate.verify_ed25519(pk, msg, sig) is True
    # Flip a byte in the signature -> fails.
    bad = bytearray(sig)
    bad[0] ^= 0xFF
    assert Substrate.verify_ed25519(pk, msg, bytes(bad)) is False


# ---------- crash recovery (WAL durability) ----------

async def test_wal_durability_after_restart(tmp_path: Path) -> None:
    """Simulate crash: write data, close DB, reopen Substrate, verify data persists."""
    sub1 = Substrate(tmp_path / "data")
    await sub1.startup()
    await sub1.kv_set("survive", b"yes")
    await sub1.audit("p", "act", {"x": 1})
    # Force WAL flush by closing connection (simulates orderly restart;
    # the SQLite WAL itself is fsync'd on every commit since synchronous=NORMAL).
    assert sub1._db is not None
    await sub1._db.close()

    sub2 = Substrate(tmp_path / "data")
    await sub2.startup()
    assert await sub2.kv_get("survive") == b"yes"
    rows = await sub2.audit_tail()
    assert rows and rows[0]["action"] == "act"


# ---------- no shutdown method (crash-only enforcement) ----------

def test_substrate_has_no_shutdown_method() -> None:
    """Crash-only: graceful shutdown is forbidden."""
    assert not hasattr(Substrate, "shutdown"), (
        "Crash-only red line: Substrate must not expose a shutdown method."
    )
    assert not hasattr(Substrate, "close"), (
        "Crash-only red line: Substrate must not expose a close method."
    )
