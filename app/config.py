"""Runtime configuration, read once from environment variables.

Every knob the deployment needs lives here so the rest of the code never
touches ``os.environ`` directly. See ``.env.example`` for the full list.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import __version__

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
PROVIDERS = ("auto", "claude", "vertex", "openai", "demo")
STORE_BACKENDS = ("sqlite", "gcs", "memory")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = os.environ.get(name, "").strip().lower() or default
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}; got {value!r}")
    return value


@dataclass(frozen=True)
class Settings:
    # --- model ---
    llm_provider: str
    model: str
    analysis_effort: str
    chat_effort: str
    vertex_project: str
    vertex_region: str
    # --- input limits ---
    max_doc_chars: int
    max_upload_bytes: int
    max_question_chars: int
    max_history_turns: int
    # --- storage ---
    store_backend: str
    data_dir: Path
    gcs_bucket: str
    # --- abuse protection ---
    rate_analyze_per_hour: int
    rate_chat_per_hour: int
    daily_analysis_cap: int
    trusted_proxy_hops: int
    # --- misc ---
    app_version: str
    log_level: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        llm_provider=_choice("LLM_PROVIDER", "auto", PROVIDERS),
        # Empty means "the provider's default model" (see llm.py / openai_provider.py).
        model=os.environ.get("FINEPRINT_MODEL", "").strip(),
        analysis_effort=_choice("FINEPRINT_ANALYSIS_EFFORT", "medium", EFFORT_LEVELS),
        chat_effort=_choice("FINEPRINT_CHAT_EFFORT", "low", EFFORT_LEVELS),
        vertex_project=os.environ.get("VERTEX_PROJECT_ID", "").strip()
        or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip(),
        vertex_region=os.environ.get("VERTEX_REGION", "").strip() or "global",
        max_doc_chars=_int("MAX_DOC_CHARS", 120_000),
        max_upload_bytes=_int("MAX_UPLOAD_BYTES", 8 * 1024 * 1024),
        max_question_chars=_int("MAX_QUESTION_CHARS", 2_000),
        max_history_turns=_int("MAX_HISTORY_TURNS", 20),
        store_backend=_choice("STORE_BACKEND", "sqlite", STORE_BACKENDS),
        data_dir=Path(os.environ.get("DATA_DIR", "").strip() or "./data"),
        gcs_bucket=os.environ.get("GCS_BUCKET", "").strip(),
        rate_analyze_per_hour=_int("RATE_ANALYZE_PER_HOUR", 12),
        rate_chat_per_hour=_int("RATE_CHAT_PER_HOUR", 60),
        daily_analysis_cap=_int("DAILY_ANALYSIS_CAP", 300),
        trusted_proxy_hops=_int("TRUSTED_PROXY_HOPS", 0),
        app_version=os.environ.get("APP_VERSION", "").strip() or __version__,
        log_level=(os.environ.get("LOG_LEVEL", "").strip() or "INFO").upper(),
    )
