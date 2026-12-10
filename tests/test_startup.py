"""Cold-start guard: starting the app must not import an unused model SDK."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CHECK = """
import sys
from app.config import get_settings
from app.llm import build_provider

provider = build_provider(get_settings())
loaded = sorted(name for name in ("anthropic", "openai") if name in sys.modules)
print(provider.name, ",".join(loaded))
"""


def run_check(**env: str) -> str:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "OPENAI_"))}
    result = subprocess.run(
        [sys.executable, "-c", CHECK],
        cwd=ROOT,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout.strip()


def test_demo_mode_imports_no_model_sdk():
    assert run_check(LLM_PROVIDER="demo") == "demo"


def test_openai_mode_imports_only_the_openai_sdk():
    assert run_check(LLM_PROVIDER="openai", OPENAI_API_KEY="test-key") == "openai openai"
