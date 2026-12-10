"""HTTP layer: routes, streaming responses, request logging and limits."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import Settings, get_settings
from .extract import SUPPORTED_SUFFIXES, ExtractionError, extract_text
from .grounding import ground
from .llm import LLMError, Progress, Provider, Result, build_provider
from .logging_setup import configure_logging
from .ratelimit import DailyCap, Decision, SlidingWindowLimiter
from .samples import BY_ID, SAMPLES
from .schemas import AnalyzeRequest, ChatRequest, Report
from .store import ReportStore, build_store, is_valid_id, new_report_id

log = logging.getLogger("fineprint")

STATIC_DIR = Path(__file__).parent / "static"
MIN_DOC_CHARS = 40
MAX_HISTORY_CHARS = 40_000
PROGRESS_STEP_CHARS = 120

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # Report ids are capability URLs: never leak them to other sites.
    "Referrer-Policy": "no-referrer",
}
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


class RequestContextMiddleware:
    """Adds security headers and a request id, and writes one access-log line.

    Implemented as plain ASGI (not ``BaseHTTPMiddleware``) so that streaming
    responses pass through untouched and client disconnects still cancel the
    upstream model call.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        status = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            if scope["path"] != "/health":
                log.info(
                    "request",
                    extra={
                        "fields": {
                            "request_id": request_id,
                            "method": scope["method"],
                            "path": scope["path"],
                            "status": status,
                            "duration_ms": round((time.perf_counter() - started) * 1000),
                        }
                    },
                )


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def client_key(request: Request, trusted_hops: int) -> str:
    """Identify the caller for rate limiting.

    ``X-Forwarded-For`` is only believed for the hops we know are our own
    proxies (Cloud Run appends the real client address as the last entry);
    anything further left is client-supplied and could be forged.
    """
    if trusted_hops > 0:
        forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",")]
        forwarded = [p for p in forwarded if p]
        if len(forwarded) >= trusted_hops:
            return forwarded[-trusted_hops]
    return request.client.host if request.client else "unknown"


def _enforce(decision: Decision, message: str) -> None:
    if not decision.allowed:
        raise HTTPException(429, message, headers={"Retry-After": str(decision.retry_after)})


def create_app(
    settings: Settings | None = None,
    provider: Provider | None = None,
    store: ReportStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    provider = provider or build_provider(settings)
    store = store or build_store(settings)
    analyze_limiter = SlidingWindowLimiter(settings.rate_analyze_per_hour, 3600)
    chat_limiter = SlidingWindowLimiter(settings.rate_chat_per_hour, 3600)
    daily_cap = DailyCap(settings.daily_analysis_cap)

    app = FastAPI(
        title="FinePrint",
        version=settings.app_version,
        description="Plain-English review of contracts and terms, with cited red flags.",
        # The bundled Swagger/ReDoc pages load scripts from a CDN, which the
        # Content-Security-Policy forbids. The schema stays at /openapi.json.
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(RequestContextMiddleware)
    log.info(
        "startup",
        extra={
            "fields": {
                "provider": provider.name,
                "model": provider.model,
                "store": store.name,
                "version": settings.app_version,
            }
        },
    )

    # ------------------------------------------------------------ meta

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": settings.app_version, "provider": provider.name}

    @app.get("/api/config")
    async def config() -> dict[str, Any]:
        return {
            "version": settings.app_version,
            "provider": provider.name,
            "provider_label": provider.label,
            "model": provider.model,
            "ai_enabled": provider.name != "demo",
            "limits": {
                "max_doc_chars": settings.max_doc_chars,
                "max_upload_bytes": settings.max_upload_bytes,
                "max_question_chars": settings.max_question_chars,
                "upload_types": list(SUPPORTED_SUFFIXES),
            },
            "samples": [{"id": s.id, "title": s.title, "blurb": s.blurb} for s in SAMPLES],
        }

    @app.get("/api/samples/{sample_id}")
    async def sample(sample_id: str) -> dict[str, str]:
        found = BY_ID.get(sample_id)
        if not found:
            raise HTTPException(404, "Unknown sample.")
        return {"id": found.id, "title": found.title, "text": found.text()}

    # ------------------------------------------------------------ input

    def _check_length(text: str) -> None:
        if len(text) < MIN_DOC_CHARS:
            raise HTTPException(422, "That is too short to be a document. Paste the full text.")
        if len(text) > settings.max_doc_chars:
            # Refuse rather than silently analysing a truncated document.
            raise HTTPException(
                413,
                f"This document has {len(text):,} characters; the limit is "
                f"{settings.max_doc_chars:,}. Paste the sections you care about.",
            )

    @app.post("/api/extract")
    async def extract(file: UploadFile) -> dict[str, Any]:
        data = await file.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            limit_mb = settings.max_upload_bytes / (1024 * 1024)
            raise HTTPException(413, f"File is larger than the {limit_mb:.0f} MB limit.")
        try:
            text = await run_in_threadpool(extract_text, file.filename or "", data)
        except ExtractionError as exc:
            raise HTTPException(422, str(exc)) from exc
        _check_length(text)
        return {"filename": file.filename, "text": text, "char_count": len(text)}

    # ------------------------------------------------------------ analysis

    @app.post("/api/analyze")
    async def analyze(body: AnalyzeRequest, request: Request) -> StreamingResponse:
        text = body.text.strip()
        _check_length(text)
        key = client_key(request, settings.trusted_proxy_hops)
        _enforce(analyze_limiter.check(key), "You have reached the hourly analysis limit.")
        _enforce(daily_cap.check(), "FinePrint has reached today's analysis budget.")

        async def events() -> AsyncIterator[str]:
            yield sse("status", {"stage": "reading", "chars": len(text)})
            try:
                analysis = None
                last_sent = 0
                async for event in provider.analyze(text):
                    if isinstance(event, Progress):
                        if event.chars - last_sent >= PROGRESS_STEP_CHARS:
                            last_sent = event.chars
                            yield sse("progress", {"chars": event.chars})
                    elif isinstance(event, Result):
                        analysis = event.analysis
                if analysis is None:
                    raise LLMError("The analysis finished without a report. Try again.")
                report = Report(
                    id=new_report_id(),
                    created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    filename=body.filename,
                    char_count=len(text),
                    provider=provider.name,
                    model=provider.model,
                    analysis=analysis,
                    grounding=ground(analysis, text),
                    document_text=text,
                )
                await run_in_threadpool(store.save, report)
                yield sse("report", report.model_dump())
            except LLMError as exc:
                log.warning("analysis failed: %s", exc.message)
                yield sse("error", {"message": exc.message})
            except Exception:
                log.exception("analysis crashed")
                yield sse("error", {"message": "Something went wrong on our side. Try again."})

        return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)

    async def _load(report_id: str) -> Report:
        if not is_valid_id(report_id):
            raise HTTPException(404, "Report not found.")
        report = await run_in_threadpool(store.get, report_id)
        if report is None:
            raise HTTPException(404, "Report not found. It may have expired.")
        return report

    @app.get("/api/reports/{report_id}")
    async def get_report(report_id: str) -> Report:
        return await _load(report_id)

    # ------------------------------------------------------------ chat

    @app.post("/api/reports/{report_id}/chat")
    async def chat(report_id: str, body: ChatRequest, request: Request) -> StreamingResponse:
        question = body.question.strip()
        if not question:
            raise HTTPException(422, "Ask a question first.")
        if len(question) > settings.max_question_chars:
            raise HTTPException(413, "That question is too long.")
        history = body.history[-settings.max_history_turns :]
        if sum(len(turn.content) for turn in history) > MAX_HISTORY_CHARS:
            raise HTTPException(413, "This conversation is too long. Start a new one.")
        key = client_key(request, settings.trusted_proxy_hops)
        _enforce(chat_limiter.check(key), "You have reached the hourly question limit.")
        report = await _load(report_id)

        async def events() -> AsyncIterator[str]:
            try:
                async for delta in provider.chat(
                    report.document_text, report.analysis, history, question
                ):
                    yield sse("delta", {"text": delta})
                yield sse("done", {})
            except LLMError as exc:
                log.warning("chat failed: %s", exc.message)
                yield sse("error", {"message": exc.message})
            except Exception:
                log.exception("chat crashed")
                yield sse("error", {"message": "Something went wrong on our side. Try again."})

        return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ------------------------------------------------------------ frontend

    index = STATIC_DIR / "index.html"
    no_cache = {"Cache-Control": "no-cache"}

    @app.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(index, headers=no_cache)

    @app.get("/r/{report_id}", include_in_schema=False)
    async def report_page(report_id: str) -> FileResponse:
        # The single-page app reads the id from the URL and fetches the report.
        return FileResponse(index, headers=no_cache)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def app_factory() -> FastAPI:  # used by `uvicorn app.main:app_factory --factory`
    return create_app()
