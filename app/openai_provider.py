"""OpenAI provider: the same ``Provider`` interface, through the official OpenAI SDK.

Uses Chat Completions with a strict JSON-schema response format for the report
(the same schema Claude receives) and plain streaming for chat. OpenAI caches
long prompt prefixes automatically, so the stable ``instructions + document``
prefix is reused across follow-up questions without extra configuration.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import openai

from .config import Settings
from .llm import (
    ANALYSIS_MAX_TOKENS,
    CHAT_MAX_TOKENS,
    REQUEST_TIMEOUT_SECONDS,
    AnalysisEvent,
    LLMError,
    Progress,
    Result,
    log,
    log_usage,
    parse_analysis,
    review_digest,
    wrap_document,
)
from .prompts import ANALYST_SYSTEM, CHAT_SYSTEM
from .schemas import ANALYSIS_JSON_SCHEMA, Analysis, ChatTurn

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


@dataclass
class _Outcome:
    """What the stream reported besides text."""

    finish_reason: str | None = None
    refusal: str = ""


@asynccontextmanager
async def _api_errors() -> AsyncIterator[None]:
    """Translate SDK exceptions into messages a visitor can act on."""
    try:
        yield
    except openai.AuthenticationError as exc:
        raise LLMError("The AI service rejected this server's credentials.", 503) from exc
    except openai.PermissionDeniedError as exc:
        raise LLMError("This server's AI credentials lack access to the model.", 503) from exc
    except openai.NotFoundError as exc:
        raise LLMError("The configured AI model was not found.", 503) from exc
    except openai.RateLimitError as exc:
        raise LLMError("The AI service is busy right now. Try again in a minute.", 429) from exc
    except openai.BadRequestError as exc:
        log.warning("bad request to model: %s", exc.message)
        raise LLMError("The AI service could not process this document.", 502) from exc
    except openai.APIStatusError as exc:
        log.warning("model API error %s", exc.status_code)
        raise LLMError("The AI service had a problem. Try again shortly.", 502) from exc
    except openai.APIConnectionError as exc:
        raise LLMError("Could not reach the AI service. Try again shortly.", 502) from exc


class OpenAIProvider:
    name = "openai"
    label = "OpenAI"

    def __init__(self, settings: Settings, client: Any) -> None:
        self.model = settings.model or DEFAULT_OPENAI_MODEL
        self._client = client

    @classmethod
    def from_env(cls, settings: Settings) -> OpenAIProvider:
        # Reads OPENAI_API_KEY from the environment.
        return cls(settings, openai.AsyncOpenAI(timeout=REQUEST_TIMEOUT_SECONDS))

    async def _deltas(self, kind: str, outcome: _Outcome, **request: Any) -> AsyncIterator[str]:
        """Stream one completion, yielding text and recording how it ended."""
        async with _api_errors():
            stream = await self._client.chat.completions.create(
                model=self.model,
                stream=True,
                stream_options={"include_usage": True},  # token counts in the last chunk
                **request,
            )
            async for chunk in stream:
                if chunk.usage:
                    log_usage(
                        kind,
                        chunk.model,
                        outcome.finish_reason,
                        input_tokens=chunk.usage.prompt_tokens,
                        output_tokens=chunk.usage.completion_tokens,
                    )
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.finish_reason:
                    outcome.finish_reason = choice.finish_reason
                if getattr(choice.delta, "refusal", None):
                    outcome.refusal += choice.delta.refusal
                if choice.delta.content:
                    yield choice.delta.content

    async def analyze(self, document: str) -> AsyncIterator[AnalysisEvent]:
        outcome = _Outcome()
        parts: list[str] = []
        received = 0
        async for delta in self._deltas(
            "analysis",
            outcome,
            messages=[
                {"role": "system", "content": ANALYST_SYSTEM},
                {
                    "role": "user",
                    "content": wrap_document(document) + "\n\nReview this document for the reader.",
                },
            ],
            # strict=True makes the reply a single object that matches the schema.
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "document_review",
                    "strict": True,
                    "schema": ANALYSIS_JSON_SCHEMA,
                },
            },
            max_completion_tokens=ANALYSIS_MAX_TOKENS,
        ):
            parts.append(delta)
            received += len(delta)
            yield Progress(received)

        if outcome.refusal or outcome.finish_reason == "content_filter":
            raise LLMError("The AI model declined to review this document.", 422)
        if outcome.finish_reason == "length":
            raise LLMError("The report for this document came out too long. Try a shorter one.")
        yield Result(parse_analysis("".join(parts)))

    async def chat(
        self, document: str, analysis: Analysis, history: list[ChatTurn], question: str
    ) -> AsyncIterator[str]:
        system = (
            CHAT_SYSTEM
            + "\n"
            + wrap_document(document)
            + "\n\n<review>\n"
            + review_digest(analysis)
            + "\n</review>"
        )
        messages = [{"role": "system", "content": system}]
        messages += [{"role": turn.role, "content": turn.content} for turn in history]
        messages.append({"role": "user", "content": question})

        outcome = _Outcome()
        sent_any = False
        async for delta in self._deltas(
            "chat", outcome, messages=messages, max_completion_tokens=CHAT_MAX_TOKENS
        ):
            sent_any = True
            yield delta

        if (outcome.refusal or outcome.finish_reason == "content_filter") and not sent_any:
            yield "I can't help with that question. Try asking about a specific clause."
        elif outcome.finish_reason == "length":
            yield "\n\n(The answer was cut off because it ran too long.)"
