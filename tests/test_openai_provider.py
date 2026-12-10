"""Tests for the OpenAI provider, with the SDK client replaced by a recording fake."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import openai
import pytest
from conftest import collect, make_settings

from app import demo, llm
from app.llm import LLMError, Progress, Result
from app.openai_provider import DEFAULT_OPENAI_MODEL, OpenAIProvider
from app.schemas import ANALYSIS_JSON_SCHEMA, ChatTurn

DOC = "Tenant shall pay rent of $2,850 per month. Landlord may enter at any time without notice."
ANALYSIS = demo.analyse(DOC)


def chunk(content=None, finish_reason=None, refusal=None, usage=None, choices=True):
    delta = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(
        model="gpt-4o-mini",
        usage=usage,
        choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)] if choices else [],
    )


def stream_of(text: str, finish_reason: str = "stop", refusal: str | None = None):
    """Chunks the way the API sends them: text pieces, a finish, then usage alone."""
    chunks = [chunk(content=text[i : i + 300]) for i in range(0, len(text), 300)]
    if refusal:
        chunks.append(chunk(refusal=refusal))
    chunks.append(chunk(finish_reason=finish_reason))
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=20)
    chunks.append(chunk(usage=usage, choices=False))
    return chunks


class FakeCompletions:
    def __init__(self, chunks=None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._chunks, self._error = chunks or [], error

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error

        async def iterate():
            for item in self._chunks:
                yield item

        return iterate()


def provider_with(chunks=None, error=None, **settings):
    completions = FakeCompletions(chunks, error)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return OpenAIProvider(make_settings(**settings), client), completions


def api_error(cls, status: int):
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return cls("nope", response=httpx.Response(status, request=request), body=None)


def test_analyze_requests_strict_json_and_parses_the_report():
    provider, completions = provider_with(stream_of(ANALYSIS.model_dump_json()))
    events = collect(provider.analyze(DOC))

    assert isinstance(events[0], Progress)
    assert isinstance(events[-1], Result) and events[-1].analysis == ANALYSIS

    (call,) = completions.calls
    assert call["model"] == DEFAULT_OPENAI_MODEL
    assert call["stream"] is True
    assert call["response_format"]["json_schema"] == {
        "name": "document_review",
        "strict": True,
        "schema": ANALYSIS_JSON_SCHEMA,
    }
    assert [m["role"] for m in call["messages"]] == ["system", "user"]
    assert DOC in call["messages"][1]["content"]


def test_model_can_be_overridden():
    provider, _ = provider_with(model="gpt-test-model")
    assert provider.model == "gpt-test-model"


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        (stream_of("", refusal="I cannot help with that."), "declined"),
        (stream_of("", finish_reason="content_filter"), "declined"),
        (stream_of('{"summary": "cut', finish_reason="length"), "too long"),
        (stream_of('{"not": "a report"}'), "could not read"),
    ],
)
def test_analyze_turns_unusable_responses_into_friendly_errors(chunks, expected):
    provider, _ = provider_with(chunks)
    with pytest.raises(LLMError, match=expected):
        collect(provider.analyze(DOC))


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (api_error(openai.AuthenticationError, 401), 503),
        (api_error(openai.PermissionDeniedError, 403), 503),
        (api_error(openai.NotFoundError, 404), 503),
        (api_error(openai.RateLimitError, 429), 429),
        (api_error(openai.BadRequestError, 400), 502),
        (api_error(openai.InternalServerError, 500), 502),
        (openai.APIConnectionError(request=httpx.Request("POST", "https://x")), 502),
    ],
)
def test_sdk_errors_are_translated(error, status):
    provider, _ = provider_with(error=error)
    with pytest.raises(LLMError) as caught:
        collect(provider.analyze(DOC))
    assert caught.value.status == status
    assert "nope" not in caught.value.message


def test_chat_sends_document_and_history_then_streams():
    provider, completions = provider_with(stream_of("Yes, at any time."))
    history = [ChatTurn(role="user", content="q1"), ChatTurn(role="assistant", content="a1")]
    answer = "".join(collect(provider.chat(DOC, ANALYSIS, history, "Can they come in?")))
    assert answer == "Yes, at any time."

    (call,) = completions.calls
    assert [m["role"] for m in call["messages"]] == ["system", "user", "assistant", "user"]
    assert DOC in call["messages"][0]["content"]
    assert "response_format" not in call


def test_chat_explains_refusals_and_truncation():
    refused, _ = provider_with(stream_of("", refusal="no"))
    assert "can't help" in "".join(collect(refused.chat(DOC, ANALYSIS, [], "q")))
    cut_off, _ = provider_with(stream_of("Partial", finish_reason="length"))
    assert "cut off" in "".join(collect(cut_off.chat(DOC, ANALYSIS, [], "q")))


def test_auto_prefers_claude_then_openai_then_demo(monkeypatch, tmp_path):
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_PROFILE",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm.Path, "home", lambda: tmp_path)
    auto = make_settings(llm_provider="auto")

    assert llm.build_provider(auto).name == "demo"
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    assert llm.build_provider(auto).name == "openai"
    assert llm.build_provider(make_settings(llm_provider="openai")).label == "OpenAI"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    assert llm.build_provider(auto).name == "claude"
