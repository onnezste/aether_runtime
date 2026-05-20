"""Registry HTTP API stub (SPEC-003).

Reads metadata from `registry/data/index.json`. AI-query endpoint uses
keyword overlap as a poor-man's relevance score; production replaces
with a real embedding-based ranker.

Run with:
    uv run uvicorn registry.api.main:app --reload --port 8000
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel


REGISTRY_ROOT = Path(__file__).resolve().parents[1]
INDEX_PATH = REGISTRY_ROOT / "data" / "index.json"


app = FastAPI(
    title="Aether Registry",
    version="1.0.0",
    description="Audited capability distribution for Project Aether kernels.",
)


def _load_index() -> dict[str, Any]:
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


# ----- read endpoints -----


@app.get("/v1/plugins")
def list_plugins(
    trust_level: str | None = None,
    platform: str | None = None,
    capability_class: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    index = _load_index()
    items = index["plugins"]
    if trust_level:
        items = [p for p in items if p["trust_level"] == trust_level]
    if platform:
        items = [p for p in items if platform in p["platforms"]]
    if capability_class:
        items = [p for p in items if p["capability_class"] == capability_class]
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@app.get("/v1/plugins/{name}")
def get_plugin(name: str) -> dict[str, Any]:
    index = _load_index()
    for p in index["plugins"]:
        if p["name"] == name:
            return p
    raise HTTPException(status_code=404, detail=f"plugin {name!r} not found")


@app.get("/v1/plugins/{name}/{version}")
def get_plugin_version(name: str, version: str) -> dict[str, Any]:
    p = get_plugin(name)
    if p["version"] != version:
        raise HTTPException(status_code=404, detail=f"version {version!r} not found")
    return p


@app.get("/v1/audits/{name}/{version}")
def get_audit(name: str, version: str) -> dict[str, Any]:
    p = get_plugin_version(name, version)
    # Stub: real registry returns a full review log
    return {
        "name": name,
        "version": version,
        "trust_level": p["trust_level"],
        "review_log": "Audit pipeline not implemented for the dev registry stub.",
    }


# ----- AI query -----


class QueryContext(BaseModel):
    platform: str | None = None
    available_memory_mb: int | None = None
    trust_threshold: str | None = None


class QueryRequest(BaseModel):
    intent: str
    context: QueryContext | None = None
    limit: int = 5


def _tokenize(text: str) -> set[str]:
    return {w.lower().strip(".,!?'\"") for w in text.split() if w.strip()}


@app.post("/v1/query")
def query(req: QueryRequest) -> dict[str, Any]:
    """Keyword-overlap ranker (cheap dev-grade implementation)."""
    index = _load_index()
    intent_tokens = _tokenize(req.intent)
    matches = []
    for p in index["plugins"]:
        # Filters
        if req.context and req.context.platform and req.context.platform not in p["platforms"]:
            continue
        if req.context and req.context.trust_threshold:
            order = {"experimental": 0, "community_signed": 1, "official_verified": 2}
            if order[p["trust_level"]] < order[req.context.trust_threshold]:
                continue
        # Score: overlap with name + keywords + intent text
        plugin_tokens = _tokenize(p["intent"]) | _tokenize(" ".join(p["keywords"])) | {p["name"]}
        common = intent_tokens & plugin_tokens
        if not common:
            continue
        score = len(common) / max(1, len(intent_tokens))
        matches.append({
            "name": p["name"],
            "version": p["version"],
            "relevance_score": round(score, 3),
            "explanation": f"matched terms: {sorted(common)}",
            "manifest": p,
            "install_command": f"aether install {p['name']}",
        })
    matches.sort(key=lambda m: m["relevance_score"], reverse=True)
    return {"matches": matches[: req.limit]}


# ----- write endpoints (stubs) -----


class IncidentReport(BaseModel):
    plugin: str
    version: str
    category: str
    description: str
    reporter_signature: str | None = None


@app.post("/v1/incidents")
def report_incident(report: IncidentReport) -> dict[str, Any]:
    # Stub: production registry would queue an audit review
    return {"received": True, "id": "stub-incident-id"}


class SubmitRequest(BaseModel):
    manifest: dict[str, Any]
    signature_hex: str


@app.post("/v1/maintainers/submit")
def submit(req: SubmitRequest) -> dict[str, Any]:
    return {
        "received": True,
        "submission_id": "stub-submission-id",
        "next_steps": "Awaiting automated scan + manual review (dev stub).",
    }


# ----- health -----


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "index_path": str(INDEX_PATH)}
