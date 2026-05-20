# Project Aether — 微内核 AI Agent 平台

> 这份文档是项目对 Claude Code 的「交接说明」。它压缩了 49 页项目计划书的所有
> 关键决定，让你能直接开始写代码。完整背景见同目录下的
> `Project_Aether_项目开发计划书_v2.pdf`。

---

## 1. 项目使命（一句话）

构建一个微内核架构的 AI Agent 平台：极小核心 + 全部能力可插拔 + 本地模型优先 +
审计制 Registry。<b>对标 OpenClaw，但用统一抽象替代它的碎片化扩展机制</b>。

---

## 2. 当前状态

- ✅ 规划完成，所有架构决定已敲定
- ⏳ 代码：未开始
- 🎯 下一步：Phase 1 内核 MVP（8-10 天）

---

## 3. 不可重新讨论的核心架构决定

这些决定经过深思，<b>不要在写代码时重新提议替代方案</b>。如果你觉得某个决定不对，
先停下来用 prose 向用户提出，得到确认再改。

### 3.1 单进程异步内核
- Python 3.11+，asyncio 单事件循环
- 不要 actor system（Pykka 等），不要多线程
- CPU 重活（embedding 等）扔到子进程，不扔线程

### 3.2 六层严格分层
```
L4 · Agent Loop          ~400 行   一次推理迭代的全过程
L3 · Session Runtime     ~300 行   会话车道、queue、checkpoint
L2 · Capability Bus      ~300 行   服务发现、版本协商、热替换
L1 · Plugin Substrate    ~500 行   加载、签名验证、生命周期
L0 · I/O Substrate       ~200 行   asyncio、网络、文件、密码、时钟
+ Policy Guard           ~250 行   横切：安全规则、token 预算、审计
+ KernelAPI              ~100 行   横切：暴露给插件的 12 个方法
                       ─────
                        ~2,050 行   内核总代码量上限
```
**上层只调下层，从不反向。** 如果发现某段代码需要下层调上层，那是架构有问题，
停下来跟用户讨论。

### 3.3 能力总线，插件不互相 import
```python
# ❌ 永远不要这样
from memory_plugin import store_turn
store_turn(...)

# ✅ 必须这样
memory = kernel.get_capability("Memory:1.0")
await memory.store_turn(...)
```
代价：多一层间接。回报：换插件不用改代码。<b>这层间接不能省。</b>

### 3.4 会话车道（Session Lanes）
- 每个 `session_id` 一条 `asyncio.Queue`
- 同 session 严格串行，不同 session 完全并发
- Lane 内的 worker 在 queue 空了就退出，下次有事件再启动

### 3.5 崩溃即重启（Crash-Only Software）
- <b>不写</b>优雅 shutdown 代码
- 所有 durable 状态写到 SQLite WAL，立即 fsync
- 进程死了直接重启，从 checkpoint 恢复
- 崩溃恢复路径 == 正常启动路径（每次启动都在测崩溃恢复）

### 3.6 签名验证硬编码在内核
```python
REGISTRY_PUBLIC_KEY = bytes.fromhex("...")  # 编译时常量，不从配置读
```
这是<b>整个项目最敏感的几十字节</b>。永远不要让插件能替换这个验证逻辑。

### 3.7 In-Process 用 sys.modules 命名空间隔离
```python
spec = importlib.util.spec_from_file_location(
    f"aether_plugin.{name}",   # ← 前缀隔离避免插件互相污染
    plugin_dir / "src" / f"{name.replace('-', '_')}.py",
)
```

---

## 4. 项目结构

```
aether/
├── kernel/
│   ├── pyproject.toml
│   ├── src/aether/
│   │   ├── __init__.py
│   │   ├── __main__.py          # CLI 入口
│   │   ├── substrate.py         # L0
│   │   ├── plugin_substrate.py  # L1
│   │   ├── capability_bus.py    # L2
│   │   ├── session_runtime.py   # L3
│   │   ├── agent_loop.py        # L4
│   │   ├── policy_guard.py      # 横切
│   │   ├── kernel_api.py        # 横切
│   │   ├── security.py          # 硬编码签名验证
│   │   └── config.py
│   └── tests/
├── plugins/
│   ├── ollama-model/
│   ├── telegram-channel/
│   └── filesystem-mcp/
├── cli/
└── docs/

aether-spec/          # 独立仓库
└── SPEC-*.md
```

---

## 5. Phase 1 实施顺序（按天）

**绝对不要跳步**。每天结束必须有可运行的代码。

| Day | 任务 | 代码量 | 验收 |
|---|---|---|---|
| 1 | L0 substrate：asyncio + SQLite WAL + 日志 | ~200 | 单元测试通过 |
| 2 | L1 不带签名版：扫目录、读 yaml、加载 in-process | ~300 | 加载一个空插件 |
| 3 | L2 capability bus：register + get + 版本协商 | ~250 | 注册取出能 work |
| 3.5 | **空插件 smoke test**（critical milestone） | ~50 | end-to-end 通 |
| 4-5 | L3 session runtime + checkpoint + 崩溃恢复 | ~300 | kill -9 后能恢复 |
| 6 | L4 agent loop 最简版（只调 model，无 tool call） | ~200 | 一次对话能跑 |
| 7 | ollama-model 插件 + in-process 链路 smoke test | ~150 | 本地问答能跑 |
| 8-9 | Out-of-process IPC + telegram-channel | ~400 | Telegram 消息能进来 |
| 10 | 端到端：Telegram → ollama → 回复 | 联调 | 5 分钟 demo |

**Day 3.5 是关键 checkpoint**。如果到那时跑不通，停下，调通再继续。
不要带着底层 bug 往上做。

---

## 6. 代码风格规范

### 必须
- Python 3.11+
- `async def` + `asyncio`，<b>不要</b> threading
- 完整 type hints（包括返回值）
- 每个文件单一职责
- 公开 API 加 docstring
- 错误处理用具体的异常类，不要裸 `except`

### 禁止
- 同步阻塞 I/O（用 httpx 不用 requests，用 aiosqlite 不用 sqlite3 直接调用——
  L0 例外可以用 sqlite3，因为它是包装层）
- `print()`，用 `kernel.log()` 或在 L0 用 logger
- 全局变量（除了 `REGISTRY_PUBLIC_KEY` 这种编译时常量）
- 插件互相 import
- 写"优雅 shutdown"代码

### 命名
- 类：`PascalCase`，如 `SessionRuntime`
- 函数：`snake_case`，如 `verify_plugin_signature`
- 私有：前缀 `_`
- Capability 名：`PascalCase:版本`，如 `Memory:1.0`

---

## 7. KernelAPI（必须稳定的接口）

这 12 个方法是 in-process 插件唯一能调的东西。<b>不要添加方法</b>（除非主版本升级）。

```python
class KernelAPI:
    # 能力注册
    def register_capability(self, name: str, version: str,
                            implementation: object,
                            provides: list[str]) -> None: ...
    def get_capability(self, name: str, version_spec: str = "*",
                       min_trust: str = "official_verified") -> object: ...
    
    # 事件
    async def emit(self, event_name: str, **payload) -> None: ...
    def on(self, event_name: str, handler: Callable) -> None: ...
    
    # 配置与存储
    def get_config(self, key: str, default=None) -> Any: ...
    async def kv_get(self, key: str) -> bytes | None: ...
    async def kv_set(self, key: str, value: bytes) -> None: ...
    
    # 日志与审计
    def log(self, level: str, msg: str, **fields) -> None: ...
    def audit(self, action: str, **fields) -> None: ...   # 必经
    
    # 资源
    def acquire_budget(self, kind: str, amount: float) -> bool: ...
    def report_usage(self, kind: str, amount: float) -> None: ...
```

**`audit()` 是必经函数**——所有有副作用的操作（发消息、写文件、调云 API）
必须调它记录。这是 Policy Guard 工作的基础。

---

## 8. 起步代码骨架

### Day 1：L0 Substrate（直接拿去用）

```python
# kernel/src/aether/substrate.py
import asyncio
import sqlite3
import logging
import json, time
from pathlib import Path

class Substrate:
    """L0 - 纯 I/O 原语层。不知道任何 agent 概念。"""
    
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(exist_ok=True)
        self.db_path = self.data_dir / "aether.db"
        self._db: sqlite3.Connection | None = None
        
        self.logger = logging.getLogger("aether")
        handler = logging.FileHandler(self.data_dir / "logs" / "kernel.log")
        handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.addHandler(handler)
        self.logger.setLevel(logging.INFO)
    
    async def startup(self):
        self._db = sqlite3.connect(str(self.db_path), isolation_level=None)
        self._db.executescript("""
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = NORMAL;
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY, value BLOB
            );
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER, plugin TEXT, action TEXT,
                params TEXT, result TEXT
            );
        """)
    
    def log(self, level: str, msg: str, **fields):
        record = {"ts": time.time(), "level": level, "msg": msg, **fields}
        self.logger.log(getattr(logging, level.upper()), json.dumps(record))
    
    async def kv_get(self, key: str) -> bytes | None:
        row = self._db.execute(
            "SELECT value FROM kv WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None
    
    async def kv_set(self, key: str, value: bytes):
        self._db.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            (key, value)
        )
    
    async def audit(self, plugin: str, action: str, **fields):
        self._db.execute(
            "INSERT INTO audit_log (ts, plugin, action, params, result) "
            "VALUES (?, ?, ?, ?, ?)",
            (int(time.time()), plugin, action, json.dumps(fields), "ok")
        )
```

### Day 4：L3 Session Runtime（核心模式）

```python
# kernel/src/aether/session_runtime.py
import asyncio
from dataclasses import dataclass, field

@dataclass
class SessionLane:
    session_id: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=100))
    running: bool = False
    last_checkpoint: int = 0

class SessionRuntime:
    def __init__(self, agent_loop, substrate):
        self.lanes: dict[str, SessionLane] = {}
        self.agent_loop = agent_loop
        self.substrate = substrate
    
    async def submit(self, session_id: str, event: dict):
        """触发器调用此方法投递事件"""
        lane = self.lanes.setdefault(
            session_id, SessionLane(session_id=session_id)
        )
        await lane.queue.put(event)
        if not lane.running:
            asyncio.create_task(self._drain(lane))
    
    async def _drain(self, lane: SessionLane):
        lane.running = True
        try:
            while not lane.queue.empty():
                event = await lane.queue.get()
                try:
                    await self.agent_loop.process(lane.session_id, event)
                    await self._checkpoint(lane)
                except Exception as e:
                    self.substrate.log(
                        "error", "agent_loop_failed",
                        session=lane.session_id, error=str(e)
                    )
                    # 关键：不退出！下一个事件继续
        finally:
            lane.running = False
    
    async def _checkpoint(self, lane: SessionLane):
        lane.last_checkpoint += 1
        await self.substrate.kv_set(
            f"session:{lane.session_id}:checkpoint",
            str(lane.last_checkpoint).encode()
        )
    
    async def recover_from_crash(self):
        """启动时调用：扫描 events 表，恢复有未处理事件的 lane"""
        # TODO: 在 Day 5 实现
        pass
```

---

## 9. 待办与悬而未决的问题

写代码过程中如果遇到这些问题，<b>停下来跟用户确认</b>：

1. **Plugin trust level 默认值**：是 `experimental` 还是 `community_signed`？
   计划书没明确，倾向 `experimental`（更安全），但用户体验上手会卡。
2. **Capability 版本协商的边界情况**：1.0 和 1.1 都注册了，查询 `1.x` 应该返回哪个？
   倾向最高版本，但需确认。
3. **SQLite vs aiosqlite**：L0 用 sqlite3（同步包装）能跑，但有 GIL 风险。
   是否一开始就上 aiosqlite？
4. **MCP SDK 版本锁定**：用最新 1.x 还是锁某个具体 minor？
5. **Telegram channel 怎么 mock 做 CI**：需要决定测试策略。

---

## 10. 不要做的事（红线）

- ❌ 写优雅 shutdown 代码（违反 3.5）
- ❌ 插件互相 import（违反 3.3）
- ❌ 把签名验证做成可拔（违反 3.6）
- ❌ 内核超过 5,000 行（违反微内核哲学）
- ❌ 单个 release 引入 ≥2 个破坏性 schema 变更（违反兼容承诺）
- ❌ 加 KernelAPI 方法（除非主版本升级）
- ❌ 在内核里用 threading（违反 3.1）
- ❌ 写"AGI 风格"过度抽象的接口（YAGNI）

---

## 11. 参考资料

- **完整规划**：`Project_Aether_项目开发计划书_v2.pdf`（同目录，49 页）
- **MCP 规范**：https://modelcontextprotocol.io
- **Crash-Only Software**（Candea & Fox 2003）：架构哲学的理论基础
- **Local-First**（Ink & Switch 2019）：另一个哲学基础
- **OpenClaw 源码**：https://github.com/openclaw/openclaw（对标项目，看它的取舍）
- **Peekaboo**（OpenClaw 官方 GUI agent）：https://github.com/openclaw/Peekaboo

---

## 12. 给 Claude Code 的工作模式建议

1. **每次开始一项任务前先读这份文档**。如果文档某条与具体代码矛盾，文档对。
2. **每完成一个层就跑测试**。L0 写完跑 L0 的测试，L1 写完跑 L0+L1 的测试。
3. **遇到设计选择就停下来问用户**。第 9 节列了已知的悬而未决问题；
   其他临时冒出来的也要问，不要默默决定。
4. **任何对 KernelAPI 的修改都要在 commit message 标 `BREAKING:`**。
5. **写 commit message 时引用本文档的章节号**。例如：
   `feat(L0): SQLite WAL setup per CLAUDE.md §8`。
6. **如果某个文件超过预算行数（参见 §3.2），重构**。不要让 L1 涨到 1000 行。
