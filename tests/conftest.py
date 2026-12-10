from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.demo import DemoProvider
from app.main import create_app
from app.samples import BY_ID
from app.store import MemoryStore


def make_settings(**overrides: Any) -> Settings:
    """Default settings with test-friendly values, plus any overrides."""
    get_settings.cache_clear()
    base = dataclasses.replace(
        get_settings(),
        llm_provider="demo",
        store_backend="memory",
        rate_analyze_per_hour=1000,
        rate_chat_per_hour=1000,
        daily_analysis_cap=0,
        trusted_proxy_hops=0,
    )
    return dataclasses.replace(base, **overrides)


@pytest.fixture
def make_client() -> Callable[..., TestClient]:
    def factory(provider: Any = None, **overrides: Any) -> TestClient:
        app = create_app(
            settings=make_settings(**overrides),
            provider=provider or DemoProvider(delay=0),
            store=MemoryStore(),
        )
        return TestClient(app)

    return factory


@pytest.fixture
def client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client()


@pytest.fixture(scope="session")
def lease() -> str:
    return BY_ID["lease"].text()


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    """Split a text/event-stream body into (event, data) pairs."""
    events = []
    for frame in body.split("\n\n"):
        if not frame.strip():
            continue
        name, data = "message", ""
        for line in frame.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        events.append((name, json.loads(data)))
    return events


def collect(stream: AsyncIterator[Any]) -> list[Any]:
    """Drain an async iterator from synchronous test code."""

    async def run() -> list[Any]:
        return [item async for item in stream]

    return asyncio.run(run())


def analyze(client: TestClient, text: str) -> dict[str, Any]:
    """Run an analysis and return the finished report."""
    response = client.post("/api/analyze", json={"text": text, "filename": "test.txt"})
    assert response.status_code == 200, response.text
    events = parse_sse(response.text)
    assert events[-1][0] == "report", events[-1]
    return events[-1][1]
