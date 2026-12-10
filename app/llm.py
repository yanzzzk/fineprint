"""Model providers.

Every provider implements the small ``Provider`` protocol below, so the HTTP
layer never knows which model it is talking to:

* ``ClaudeProvider`` (this module): Claude through the official Anthropic SDK,
  on the Claude API (``LLM_PROVIDER=claude``) or Google Cloud Vertex AI
  (``LLM_PROVIDER=vertex``).
* ``OpenAIProvider`` (``openai_provider.py``): OpenAI models through the
  official OpenAI SDK (``LLM_PROVIDER=openai``).
* ``DemoProvider`` (``demo.py``): an offline keyword heuristic, used when no
  credentials are configured and in the test suite.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from .config import Settings
from .prompts import ANALYST_SYSTEM, CHAT_SYSTEM
from .schemas import ANALYSIS_JSON_SCHEMA, Analysis, ChatTurn, normalise

log = logging.getLogger("fineprint.llm")

# Lets the API re-run a request on Anthropic's recommended fallback model if a
# safety classifier declines it, instead of returning the refusal to us.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
ANALYSIS_MAX_TOKENS = 16_000
CHAT_MAX_TOKENS = 8_000
REQUEST_TIMEOUT_SECONDS = 240.0


class LLMError(Exception):
    """A model call failed. ``message`` is written for the end user."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Progress:
    """Characters of the report generated so far."""

    chars: int


@dataclass(frozen=True)
class Result:
    analysis: Analysis


AnalysisEvent = Progress | Result


class Provider(Protocol):
    name: str  # machine id: claude | vertex | openai | demo
    label: str  # shown in the UI
    model: str

    def analyze(self, document: str) -> AsyncIterator[AnalysisEvent]:
        """Yield ``Progress`` events, then exactly one ``Result``."""
        ...

    def chat(
        self, document: str, analysis: Analysis, history: list[ChatTurn], question: str
    ) -> AsyncIterator[str]:
        """Yield the answer as text deltas."""
        ...


def wrap_document(document: str) -> str:
    """Fence the untrusted document so it cannot close its own tag."""
    return "<document>\n" + document.replace("</document>", "</ document>") + "\n</document>"


def review_digest(analysis: Analysis) -> str:
    """Compact, deterministic recap of the report for the chat system prompt."""
    lines = [
        f"Document type: {analysis.document_type}",
        f"Risk: {analysis.risk_score}/100 ({analysis.risk_level})",
        f"Verdict: {analysis.verdict}",
    ]
    if analysis.red_flags:
        lines.append("Red flags already shown to the reader:")
        lines += [f"- [{f.severity}] {f.headline}" for f in analysis.red_flags]
    return "\n".join(lines)


def parse_analysis(text: str) -> Analysis:
    """Validate a model's JSON reply against the report schema."""
    try:
        return normalise(Analysis.model_validate_json(text))
    except ValidationError as exc:
        log.error("model returned an invalid report: %s", exc.errors()[:3])
        raise LLMError("The AI model returned a report we could not read. Try again.") from exc


def log_usage(kind: str, model: str, stop_reason: str | None, **tokens: int | None) -> None:
    """One structured line per model call: sizes and outcome, never content."""
    fields = {"kind": kind, "model": model, "stop_reason": stop_reason, **tokens}
    log.info("model call", extra={"fields": fields})


@asynccontextmanager
async def _api_errors() -> AsyncIterator[None]:
    """Translate SDK exceptions into messages a visitor can act on."""
    import anthropic  # lazy: see ClaudeProvider.for_claude_api

    try:
        yield
    except anthropic.AuthenticationError as exc:
        raise LLMError("The AI service rejected this server's credentials.", 503) from exc
    except anthropic.PermissionDeniedError as exc:
        raise LLMError("This server's AI credentials lack access to the model.", 503) from exc
    except anthropic.NotFoundError as exc:
        raise LLMError("The configured AI model was not found.", 503) from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("The AI service is busy right now. Try again in a minute.", 429) from exc
    except anthropic.BadRequestError as exc:
        log.warning("bad request to model: %s", exc.message)
        raise LLMError("The AI service could not process this document.", 502) from exc
    except anthropic.APIStatusError as exc:
        log.warning("model API error %s", exc.status_code)
        raise LLMError("The AI service had a problem. Try again shortly.", 502) from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Could not reach the AI service. Try again shortly.", 502) from exc


class ClaudeProvider:
    def __init__(
        self,
        settings: Settings,
        client: Any,
        *,
        name: str = "claude",
        server_fallback: bool = True,
    ) -> None:
        self.name = name
        self.label = "Claude"
        self.model = settings.model or DEFAULT_CLAUDE_MODEL
        self._settings = settings
        self._client = client
        # Server-side fallbacks exist on the Claude API but not on Vertex AI.
        self._server_fallback = server_fallback

    @classmethod
    def for_claude_api(cls, settings: Settings) -> ClaudeProvider:
        # The SDK is imported only when this provider is selected: importing it
        # takes most of a cold start, which the other providers should not pay.
        import anthropic

        # Zero-arg client: resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an
        # `ant auth login` profile on its own.
        client = anthropic.AsyncAnthropic(timeout=REQUEST_TIMEOUT_SECONDS)
        return cls(settings, client)

    @classmethod
    def for_vertex(cls, settings: Settings) -> ClaudeProvider:
        if not settings.vertex_project:
            raise ValueError("LLM_PROVIDER=vertex requires VERTEX_PROJECT_ID")
        import anthropic  # lazy: see for_claude_api

        client = anthropic.AsyncAnthropicVertex(
            project_id=settings.vertex_project,
            region=settings.vertex_region,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        return cls(settings, client, name="vertex", server_fallback=False)

    def _stream(self, **kwargs: Any) -> Any:
        if self._server_fallback:
            return self._client.beta.messages.stream(
                betas=[FALLBACK_BETA], fallbacks="default", **kwargs
            )
        return self._client.messages.stream(**kwargs)

    def _log_usage(self, kind: str, message: Any) -> None:
        usage = message.usage
        log_usage(
            kind,
            message.model,
            message.stop_reason,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None),
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None),
        )

    async def analyze(self, document: str) -> AsyncIterator[AnalysisEvent]:
        async with (
            _api_errors(),
            self._stream(
                model=self.model,
                max_tokens=ANALYSIS_MAX_TOKENS,
                system=ANALYST_SYSTEM,
                messages=[
                    {
                        "role": "user",
                        "content": wrap_document(document)
                        + "\n\nReview this document for the reader.",
                    }
                ],
                # Thinking is adaptive by default on current models; effort sets its
                # depth. The schema makes the reply a single valid JSON object.
                output_config={
                    "effort": self._settings.analysis_effort,
                    "format": {"type": "json_schema", "schema": ANALYSIS_JSON_SCHEMA},
                },
            ) as stream,
        ):
            received = 0
            async for delta in stream.text_stream:
                received += len(delta)
                yield Progress(received)
            message = await stream.get_final_message()

        self._log_usage("analysis", message)
        if message.stop_reason == "refusal":
            raise LLMError("The AI model declined to review this document.", 422)
        if message.stop_reason == "max_tokens":
            raise LLMError("The report for this document came out too long. Try a shorter one.")
        text = next((block.text for block in message.content if block.type == "text"), "")
        yield Result(parse_analysis(text))

    async def chat(
        self, document: str, analysis: Analysis, history: list[ChatTurn], question: str
    ) -> AsyncIterator[str]:
        # Stable prefix (instructions + document + recap) is marked cacheable so
        # follow-up questions about the same document re-read it at a fraction
        # of the cost. Only the conversation itself changes between requests.
        system = [
            {"type": "text", "text": CHAT_SYSTEM},
            {
                "type": "text",
                "text": wrap_document(document)
                + "\n\n<review>\n"
                + review_digest(analysis)
                + "\n</review>",
                "cache_control": {"type": "ephemeral"},
            },
        ]
        messages = [{"role": turn.role, "content": turn.content} for turn in history]
        while messages and messages[0]["role"] != "user":
            messages.pop(0)  # the API requires the first turn to be the user's
        messages.append({"role": "user", "content": question})

        sent_any = False
        async with (
            _api_errors(),
            self._stream(
                model=self.model,
                max_tokens=CHAT_MAX_TOKENS,
                system=system,
                messages=messages,
                output_config={"effort": self._settings.chat_effort},
            ) as stream,
        ):
            async for delta in stream.text_stream:
                sent_any = True
                yield delta
            message = await stream.get_final_message()

        self._log_usage("chat", message)
        if message.stop_reason == "refusal" and not sent_any:
            yield "I can't help with that question. Try asking about a specific clause."
        elif message.stop_reason == "max_tokens":
            yield "\n\n(The answer was cut off because it ran too long.)"


def has_anthropic_credentials() -> bool:
    """Best-effort check for credentials the Anthropic SDK would pick up."""
    env_names = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
    if any(os.environ.get(name, "").strip() for name in env_names):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


def build_provider(settings: Settings) -> Provider:
    """Pick the provider. ``auto`` uses whichever credentials are configured."""
    choice = settings.llm_provider
    if choice == "auto":
        if has_anthropic_credentials():
            choice = "claude"
        elif os.environ.get("OPENAI_API_KEY", "").strip():
            choice = "openai"
        else:
            choice = "demo"
    if choice == "claude":
        return ClaudeProvider.for_claude_api(settings)
    if choice == "vertex":
        return ClaudeProvider.for_vertex(settings)
    if choice == "openai":
        # Each SDK is imported only for the provider that uses it (cold-start time).
        from .openai_provider import OpenAIProvider

        return OpenAIProvider.from_env(settings)
    from .demo import DemoProvider

    return DemoProvider()
