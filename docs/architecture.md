# Architecture

## Request flow

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI app (Cloud Run)
    participant M as Model (Claude / OpenAI)
    participant S as Report store

    B->>A: POST /api/extract (file)
    A-->>B: extracted text
    B->>A: POST /api/analyze {text}
    A->>A: validate length, rate limit, daily cap
    A->>M: system prompt + fenced document + JSON schema (streaming)
    loop while the model writes
        M-->>A: partial output
        A-->>B: event: progress
    end
    A->>A: validate JSON against schema, locate every quote in the source
    A->>S: save report under an unguessable id
    A-->>B: event: report {analysis, grounding, id}
    B->>A: POST /api/reports/{id}/chat {question, history}
    A->>S: load report
    A->>M: document + review as context, question (streaming)
    M-->>A: answer tokens
    A-->>B: event: delta … event: done
```

## Components

### HTTP layer (`app/main.py`)

A FastAPI application built by a factory, `create_app(settings, provider,
store)`. Injecting the three dependencies is what makes the test suite fast and
hermetic: tests pass an in-memory store and a fake provider.

- **Streaming.** Analysis and chat respond with server-sent events over a
  `POST`. The browser reads the stream with `fetch`, so no WebSocket
  infrastructure is needed and the service stays stateless.
- **Middleware.** One pure-ASGI middleware adds security headers and a request
  id and writes one structured log line per request. It is ASGI-level (not
  `BaseHTTPMiddleware`) so it does not buffer streamed responses.
- **Limits.** A sliding-window limiter per client address and a global daily
  cap protect the model budget. Oversized documents are rejected with a clear
  message; they are never silently truncated, because a review of half a
  contract is worse than no review.

### Provider interface (`app/llm.py`)

```python
class Provider(Protocol):
    name: str
    label: str
    model: str

    def analyze(self, document: str) -> AsyncIterator[Progress | Result]: ...
    def chat(self, document, analysis, history, question) -> AsyncIterator[str]: ...
```

Three implementations:

| Provider | Module | Notes |
| --- | --- | --- |
| Claude | `llm.py` | Anthropic SDK; Claude API or Vertex AI. Structured output via JSON schema, adaptive thinking with configurable effort, prompt caching of the document for chat. |
| OpenAI | `openai_provider.py` | OpenAI SDK; strict JSON-schema response format, streamed. |
| Demo | `demo.py` | Offline rules. Used when no credentials exist and in tests. |

Each provider translates its SDK's exceptions into one `LLMError` with a
message that is safe to show a visitor and an HTTP status; raw provider errors
are logged, never returned.

### Structured output (`app/schemas.py`)

The report is one Pydantic model, `Analysis`. The same model:

1. generates the JSON schema sent to the model, so the model is constrained to
   the exact shape the UI renders;
2. validates the model's reply;
3. is the type stored and returned by the API.

One definition, so prompt, validation and API cannot drift apart.

### Grounding (`app/grounding.py`)

Models paraphrase, re-wrap whitespace and change quote characters even when
asked for verbatim quotes. `locate()` normalises both the quote and the
document (case, whitespace, typographic quotes and dashes), finds the match,
and maps it back to offsets in the *original* text. If the model elided the
middle of a clause with an ellipsis, the longest fragment is matched instead.

A quote that cannot be found gets no span, and the UI labels it "unverified".
This is the product's main defence against hallucinated clauses: it is
deterministic, costs nothing, and fails visibly.

### Prompt design (`app/prompts.py`)

- The document is wrapped in `<document>` tags, and any closing tag inside the
  text is neutralised, so document content cannot escape its fence.
- The system prompt tells the model to treat the document as data and to ignore
  instructions inside it.
- Severity is calibrated with explicit definitions ("high: could cost
  significant money or rights…"), and the risk score has defined bands, so
  scores are comparable across documents.
- System prompts are byte-stable (no timestamps or ids), which keeps them
  cacheable.

### Storage (`app/store.py`)

Three interchangeable backends behind `save(report)` / `get(id)`: SQLite for
local use, Cloud Storage in production (Cloud Run containers are stateless and
may run more than one instance), memory in tests. Report ids are 96 bits from
`secrets.token_urlsafe`, which makes a report link a capability: possession of
the link is the permission.

### Frontend (`app/static/`)

Plain HTML, CSS and a single ES module; no framework and no build step, so the
container serves exactly the files in the repository. The DOM is built with
`textContent` and element constructors only. Model output never passes through
`innerHTML`, which, together with the Content-Security-Policy, rules out
script injection from a malicious document or model response.

## Key decisions and trade-offs

| Decision | Why | Trade-off |
| --- | --- | --- |
| Server-side grounding of quotes | Hallucinated clauses are the worst failure for this product | Slight paraphrases show as "unverified" rather than being fuzzy-matched |
| Whole document in context, no retrieval | Contracts fit in the context window; clauses reference each other, so chunking loses meaning | Upper bound on document size (120k characters) |
| Streaming over SSE | An analysis takes many seconds; progress keeps the user informed and avoids proxy timeouts | Slightly more client code than a single JSON response |
| Provider abstraction | Not tied to one vendor; demo mode makes the app testable with no key | A lowest-common-denominator interface |
| Cloud Run, scale to zero | No servers to patch, costs nothing when idle, HTTPS out of the box | A cold start of several seconds after idle periods (about 7 s measured; each model SDK is imported only for the provider in use to keep it short) |
| In-memory rate limits | No extra infrastructure | Approximate across instances; instance count is capped to bound this |
| Capability URLs instead of accounts | Zero-friction sharing, no personal data collected | Anyone with the link can read the report |

## What I would add next

- OCR for scanned PDFs.
- Side-by-side comparison of two versions of a contract.
- Jurisdiction-aware checks (for example, which lease clauses are unenforceable locally).
- A shared rate-limit store (Redis/Memorystore) if traffic justified more than a couple of instances.
