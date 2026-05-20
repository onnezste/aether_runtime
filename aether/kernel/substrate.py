"""L0 — I/O substrate.

Pure primitives. Knows nothing about agents, capabilities, or plugins.
Higher layers depend on this; this depends on nothing in the project.

Provides:
    - asyncio event loop bootstrap
    - aiosqlite with WAL + fsync
    - httpx async client factory
    - Ed25519 signature verification wrapper
    - structlog structured logging
    - monotonic clock
    - asyncio subprocess spawn helper
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import structlog
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value BLOB NOT NULL,
    ts    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL    NOT NULL,
    plugin  TEXT    NOT NULL,
    action  TEXT    NOT NULL,
    params  TEXT    NOT NULL,
    result  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_plugin ON audit_log(plugin);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

CREATE TABLE IF NOT EXISTS session_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    ts          REAL NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sm_session ON session_messages(session_id);

CREATE TABLE IF NOT EXISTS session_checkpoints (
    session_id   TEXT PRIMARY KEY,
    last_event   INTEGER NOT NULL,
    ts           REAL    NOT NULL,
    state        BLOB
);

CREATE TABLE IF NOT EXISTS event_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    payload     TEXT NOT NULL,
    enqueued_at REAL NOT NULL,
    processed   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_eq_unprocessed ON event_queue(processed, session_id);

CREATE TABLE IF NOT EXISTS plugin_state (
    name        TEXT PRIMARY KEY,
    state       TEXT NOT NULL,
    version     TEXT NOT NULL,
    ts          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS budget_usage (
    kind        TEXT NOT NULL,
    day         TEXT NOT NULL,
    consumed    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, day)
);
"""


# ---------------------------------------------------------------------------
# Substrate
# ---------------------------------------------------------------------------


class Substrate:
    """L0 - pure I/O primitives.

    Stateless from the agent's perspective. The only state is the
    SQLite connection and the structlog logger, both opened during
    `startup()` and re-openable from disk after a crash.
    """

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir: Path = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(exist_ok=True)

        self.db_path: Path = self.data_dir / "aether.db"
        self._db: aiosqlite.Connection | None = None

        # structlog writes to stderr; stdout is reserved for the CLI's
        # human-readable / wire-protocol output (e.g. MCP server stdio).
        import sys
        structlog.configure(
            processors=[
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
                structlog.processors.dict_tracebacks,
                structlog.processors.JSONRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(20),  # INFO
            logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        )
        self.logger = structlog.get_logger("aether")

    # -- lifecycle ---------------------------------------------------------

    async def startup(self) -> None:
        self._db = await aiosqlite.connect(self.db_path)
        # aiosqlite 0.22.x spawns a non-daemon worker thread per connection;
        # without this patch the interpreter hangs after asyncio.run() returns
        # because Python waits for non-daemon threads to finish. We mark it
        # daemon so process death cleans it up — which is the crash-only model.
        try:
            self._db.daemon = True
        except AttributeError:
            pass
        # WAL is the durability foundation for crash-only operation.
        await self._db.execute("PRAGMA journal_mode = WAL")
        await self._db.execute("PRAGMA synchronous = NORMAL")
        await self._db.executescript(SCHEMA)
        await self._db.commit()

        self.logger.info("substrate.startup", data_dir=str(self.data_dir))

    # NOTE: No `shutdown()`. Crash-only: process death is the only exit path.

    # -- kv ----------------------------------------------------------------

    async def kv_get(self, key: str) -> bytes | None:
        assert self._db is not None
        async with self._db.execute(
            "SELECT value FROM kv WHERE key = ?", (key,)
        ) as cur:
            row = await cur.fetchone()
        return bytes(row[0]) if row else None

    async def kv_set(self, key: str, value: bytes) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT OR REPLACE INTO kv (key, value, ts) VALUES (?, ?, ?)",
            (key, value, time.time()),
        )
        await self._db.commit()

    async def kv_delete(self, key: str) -> None:
        assert self._db is not None
        await self._db.execute("DELETE FROM kv WHERE key = ?", (key,))
        await self._db.commit()

    # -- audit log ---------------------------------------------------------

    async def audit(
        self,
        plugin: str,
        action: str,
        params: dict[str, Any] | None = None,
        result: str = "ok",
    ) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT INTO audit_log (ts, plugin, action, params, result) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                time.time(),
                plugin,
                action,
                json.dumps(params or {}, ensure_ascii=False, default=str),
                result,
            ),
        )
        await self._db.commit()

    async def audit_tail(self, n: int = 50) -> list[dict[str, Any]]:
        assert self._db is not None
        async with self._db.execute(
            "SELECT id, ts, plugin, action, params, result "
            "FROM audit_log ORDER BY id DESC LIMIT ?",
            (n,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            {
                "id": r[0],
                "ts": r[1],
                "plugin": r[2],
                "action": r[3],
                "params": json.loads(r[4]) if r[4] else {},
                "result": r[5],
            }
            for r in rows
        ]

    # -- session messages --------------------------------------------------

    async def append_message(
        self, session_id: str, role: str, content: str
    ) -> int:
        assert self._db is not None
        cur = await self._db.execute(
            "INSERT INTO session_messages (session_id, ts, role, content) "
            "VALUES (?, ?, ?, ?)",
            (session_id, time.time(), role, content),
        )
        await self._db.commit()
        return cur.lastrowid or 0

    async def load_messages(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        assert self._db is not None
        async with self._db.execute(
            "SELECT id, ts, role, content FROM session_messages "
            "WHERE session_id = ? ORDER BY id ASC LIMIT ?",
            (session_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [
            {"id": r[0], "ts": r[1], "role": r[2], "content": r[3]} for r in rows
        ]

    # -- event queue (durable) ---------------------------------------------

    async def enqueue_event(self, session_id: str, payload: dict[str, Any]) -> int:
        assert self._db is not None
        cur = await self._db.execute(
            "INSERT INTO event_queue (session_id, payload, enqueued_at, processed) "
            "VALUES (?, ?, ?, 0)",
            (session_id, json.dumps(payload, ensure_ascii=False, default=str), time.time()),
        )
        await self._db.commit()
        return cur.lastrowid or 0

    async def mark_event_processed(self, event_id: int) -> None:
        assert self._db is not None
        await self._db.execute(
            "UPDATE event_queue SET processed = 1 WHERE id = ?", (event_id,)
        )
        await self._db.commit()

    async def unprocessed_events(self) -> list[dict[str, Any]]:
        assert self._db is not None
        async with self._db.execute(
            "SELECT id, session_id, payload, enqueued_at "
            "FROM event_queue WHERE processed = 0 ORDER BY id ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [
            {
                "id": r[0],
                "session_id": r[1],
                "payload": json.loads(r[2]),
                "enqueued_at": r[3],
            }
            for r in rows
        ]

    # -- session checkpoint ------------------------------------------------

    async def save_checkpoint(
        self, session_id: str, last_event: int, state: bytes | None = None
    ) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT OR REPLACE INTO session_checkpoints "
            "(session_id, last_event, ts, state) VALUES (?, ?, ?, ?)",
            (session_id, last_event, time.time(), state),
        )
        await self._db.commit()

    async def load_checkpoint(self, session_id: str) -> dict[str, Any] | None:
        assert self._db is not None
        async with self._db.execute(
            "SELECT last_event, ts, state FROM session_checkpoints "
            "WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return {"last_event": row[0], "ts": row[1], "state": row[2]}

    # -- plugin state ------------------------------------------------------

    async def set_plugin_state(self, name: str, state: str, version: str) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT OR REPLACE INTO plugin_state (name, state, version, ts) "
            "VALUES (?, ?, ?, ?)",
            (name, state, version, time.time()),
        )
        await self._db.commit()

    async def get_plugin_state(self, name: str) -> dict[str, Any] | None:
        assert self._db is not None
        async with self._db.execute(
            "SELECT state, version, ts FROM plugin_state WHERE name = ?", (name,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return {"state": row[0], "version": row[1], "ts": row[2]}

    # -- budget ------------------------------------------------------------

    async def acquire_budget(self, kind: str, amount: float, daily_cap: float) -> bool:
        """Atomic check-and-add. Returns True if allowed, False if exceeded."""
        assert self._db is not None
        day = time.strftime("%Y-%m-%d", time.gmtime())
        await self._db.execute("BEGIN IMMEDIATE")
        try:
            async with self._db.execute(
                "SELECT consumed FROM budget_usage WHERE kind = ? AND day = ?",
                (kind, day),
            ) as cur:
                row = await cur.fetchone()
            consumed = row[0] if row else 0.0
            if consumed + amount > daily_cap:
                await self._db.execute("ROLLBACK")
                return False
            await self._db.execute(
                "INSERT INTO budget_usage (kind, day, consumed) VALUES (?, ?, ?) "
                "ON CONFLICT(kind, day) DO UPDATE SET consumed = consumed + ?",
                (kind, day, amount, amount),
            )
            await self._db.execute("COMMIT")
            return True
        except Exception:
            await self._db.execute("ROLLBACK")
            raise

    # -- HTTP --------------------------------------------------------------

    def http_client(self, **kw: Any) -> httpx.AsyncClient:
        """Build a fresh AsyncClient. Caller is responsible for context-managing it.

        We don't keep a long-lived client because asyncio.run() cannot reliably
        close one at exit (crash-only design treats process death as cleanup).
        """
        kw.setdefault("timeout", 60.0)
        return httpx.AsyncClient(**kw)

    # -- subprocess --------------------------------------------------------

    async def spawn(
        self,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: int | None = asyncio.subprocess.PIPE,
        stdout: int | None = asyncio.subprocess.PIPE,
        stderr: int | None = asyncio.subprocess.PIPE,
    ) -> asyncio.subprocess.Process:
        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        return await asyncio.create_subprocess_exec(
            *argv,
            env=full_env,
            cwd=str(cwd) if cwd else None,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    # -- crypto ------------------------------------------------------------

    @staticmethod
    def verify_ed25519(public_key: bytes, message: bytes, signature: bytes) -> bool:
        try:
            VerifyKey(public_key).verify(message, signature)
            return True
        except BadSignatureError:
            return False
        except Exception:
            return False

    # -- clock & log -------------------------------------------------------

    @staticmethod
    def now() -> float:
        return time.time()

    @staticmethod
    def monotonic() -> float:
        return time.monotonic()

    def log(self, level: str, msg: str, **fields: Any) -> None:
        getattr(self.logger, level.lower(), self.logger.info)(msg, **fields)

    # -- utility -----------------------------------------------------------

    @staticmethod
    def which(cmd: str) -> str | None:
        return shutil.which(cmd)
