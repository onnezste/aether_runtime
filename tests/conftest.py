"""Shared pytest fixtures."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import pytest_asyncio

from aether.kernel.substrate import Substrate


@pytest_asyncio.fixture
async def substrate(tmp_path: Path) -> Substrate:
    sub = Substrate(tmp_path / "data")
    await sub.startup()
    return sub
