"""Skill loader plugin.

Skills are Markdown files with YAML frontmatter:

    ---
    name: concise-replies
    description: Reply tersely, no preamble
    when_to_use: When the user asks short factual questions
    keywords: [terse, brief, short]
    ---

    # Body
    Reply in <= 2 sentences. Never apologize. ...

This plugin scans configured skill directories on register(), parses
each file, and exposes them via the Skill:1.0 capability. The agent
loop picks up active skills and stitches them into the system prompt.

The same SKILL.md format is interoperable with the broader skill
ecosystem (Claude Code, Codex, etc.).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


SKILL_DEFAULT_DIRS = [
    "~/.aether/skills",
    # In-repo bundled skills (referenced by tests + examples)
    "${REPO_ROOT}/examples/skills",
]

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


@dataclass(slots=True)
class Skill:
    name: str
    description: str
    when_to_use: str
    body: str
    keywords: tuple[str, ...] = field(default_factory=tuple)
    source_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "when_to_use": self.when_to_use,
            "keywords": list(self.keywords),
            "source_path": self.source_path,
            "body_chars": len(self.body),
        }


class SkillLoaderPlugin:
    name = "skill-loader"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.skills: dict[str, Skill] = {}

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        configured = kernel.get_config("skill.dirs")
        dirs = configured if configured else SKILL_DEFAULT_DIRS
        self._scan(dirs)
        kernel.register_capability(
            "Skill",
            "1.0.0",
            self,
            provides=["list_skills", "get_skill", "compose_prompt", "match"],
            trust_level="experimental",
        )
        kernel.log(
            "info",
            "skill_loader.registered",
            skill_count=len(self.skills),
            dirs=dirs,
        )

    # -- discovery ---------------------------------------------------------

    def _scan(self, dirs: list[str]) -> None:
        repo_root = str(Path(__file__).resolve().parents[3])
        for raw in dirs:
            base = Path(raw.replace("${REPO_ROOT}", repo_root)).expanduser()
            if not base.is_dir():
                continue
            for path in base.rglob("SKILL.md"):
                try:
                    skill = self._parse(path)
                except Exception as e:
                    if self.kernel is not None:
                        self.kernel.log("warning", "skill.parse_failed",
                                        path=str(path), error=str(e))
                    continue
                self.skills[skill.name] = skill

    @staticmethod
    def _parse(path: Path) -> Skill:
        raw = path.read_text(encoding="utf-8")
        m = _FRONTMATTER_RE.match(raw)
        if m is None:
            raise ValueError(f"{path}: missing YAML frontmatter")
        meta = yaml.safe_load(m.group(1)) or {}
        body = m.group(2).strip()
        if not meta.get("name"):
            raise ValueError(f"{path}: frontmatter must include `name`")
        return Skill(
            name=str(meta["name"]),
            description=str(meta.get("description", "")),
            when_to_use=str(meta.get("when_to_use", "")),
            body=body,
            keywords=tuple(meta.get("keywords", []) or ()),
            source_path=str(path),
        )

    # -- capability surface ------------------------------------------------

    def list_skills(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in self.skills.values()]

    def get_skill(self, name: str) -> dict[str, Any] | None:
        s = self.skills.get(name)
        if s is None:
            return None
        return {**s.to_dict(), "body": s.body}

    def match(self, query: str = "") -> list[str]:
        """Return names of skills whose triggers match the query.

        MVP: substring match on when_to_use + keywords. Real version
        will use embedding similarity.
        """
        q = (query or "").lower().strip()
        if not q:
            return []
        out: list[str] = []
        for s in self.skills.values():
            haystack = (s.when_to_use + " " + " ".join(s.keywords)).lower()
            if any(token in haystack for token in q.split()):
                out.append(s.name)
        return out

    def compose_prompt(
        self,
        query: str = "",
        always: bool = False,
    ) -> str:
        """Return a block of skill bodies suitable for system-prompt injection.

        - `always=True`  → include every skill body
        - `always=False` → include only skills whose triggers match `query`
        """
        if always:
            selected = list(self.skills.values())
        else:
            names = set(self.match(query)) if query else set()
            selected = [self.skills[n] for n in names]
        if not selected:
            return ""
        parts = ["# Active skills (load these instructions into context):"]
        for s in selected:
            parts.append(f"\n## {s.name}")
            if s.description:
                parts.append(f"*{s.description}*\n")
            parts.append(s.body)
        return "\n".join(parts)


def create_plugin() -> SkillLoaderPlugin:
    return SkillLoaderPlugin()
