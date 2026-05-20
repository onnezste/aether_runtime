"""skill-loader plugin tests."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aether.kernel.agent_loop import AgentLoop
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import ActionValidator, BudgetTracker
from aether.kernel.substrate import Substrate
from aether.kernel.types import Event


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"
SKILL_FIXTURES = REPO / "examples" / "skills"


@pytest.fixture
def plugins_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    shutil.copytree(PLUGINS / "skill-loader", root / "skill-loader")
    return root


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    target = tmp_path / "skills"
    target.mkdir()
    shutil.copytree(SKILL_FIXTURES / "concise-replies", target / "concise-replies")
    shutil.copytree(SKILL_FIXTURES / "code-review", target / "code-review")
    return target


async def test_skill_loader_loads_examples(
    substrate: Substrate, plugins_root: Path, skills_dir: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"skill.dirs": [str(skills_dir)]},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    skills = bus.get("Skill", min_trust="experimental")
    listed = skills.list_skills()
    names = {s["name"] for s in listed}
    assert {"concise-replies", "code-review"} <= names


async def test_get_skill_returns_body(
    substrate: Substrate, plugins_root: Path, skills_dir: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"skill.dirs": [str(skills_dir)]},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    skills = bus.get("Skill", min_trust="experimental")
    s = skills.get_skill("concise-replies")
    assert s is not None
    assert "two sentences" in s["body"].lower()


async def test_match_finds_skills_by_keyword(
    substrate: Substrate, plugins_root: Path, skills_dir: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"skill.dirs": [str(skills_dir)]},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    skills = bus.get("Skill", min_trust="experimental")
    assert "concise-replies" in skills.match("terse")
    assert "code-review" in skills.match("review this diff")
    assert skills.match("") == []


async def test_compose_prompt_concatenates(
    substrate: Substrate, plugins_root: Path, skills_dir: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"skill.dirs": [str(skills_dir)]},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    skills = bus.get("Skill", min_trust="experimental")
    block = skills.compose_prompt(always=True)
    assert "Active skills" in block
    assert "concise-replies" in block
    assert "code-review" in block


class _CaptureModel:
    def __init__(self) -> None:
        self.last_messages: list[dict] | None = None

    async def complete(self, messages, tools=None, model=None):
        self.last_messages = list(messages)
        return {"content": "ok", "tool_calls": []}


async def test_agent_loop_injects_skills_into_system_prompt(
    substrate: Substrate, plugins_root: Path, skills_dir: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"skill.dirs": [str(skills_dir)]},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    model = _CaptureModel()
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    loop = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    await loop.process("s1", Event(type="msg", session_id="s1", payload={"text": "hi"}))

    assert model.last_messages is not None
    system = model.last_messages[0]
    assert system["role"] == "system"
    assert "concise-replies" in system["content"]
    assert "code-review" in system["content"]
