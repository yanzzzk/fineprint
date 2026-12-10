# FinePrint

**AI that reads the fine print, so you know what you are signing.**

Paste or upload a lease, employment offer, contract or terms of service.
FinePrint returns a plain-English summary, a risk score, the key terms, and a
ranked list of red flags. Every red flag quotes the document, and one click
takes you to the exact clause, highlighted in the original text. Then ask
follow-up questions and get answers grounded in the document.

**Live app:** https://fineprint-6xdn43egza-uc.a.run.app (running on OpenAI `gpt-4o-mini`) · **Demo video:** [docs/demo.mp4](docs/demo.mp4) · **Slides:** [docs/FinePrint-presentation.pptx](docs/FinePrint-presentation.pptx)

![FinePrint report: risk score, key terms and red flags on the left, the source document with highlighted clauses on the right](docs/img/report.png)

## Why

People sign documents they have not read: the average lease or terms of service
takes longer to read than most people are willing to spend, and the clauses
that matter are written to be skimmed past. A general chatbot can summarise a
document, but it can also invent a clause that is not there. FinePrint is built
around one rule: **nothing is shown as a finding unless it can be pointed to in
the text.**

## Features

- **Review in seconds.** Summary, verdict, 0–100 risk score, key terms (rent,
  notice periods, fees), red flags by severity, terms in your favour, things
  the document is missing, and questions to ask before signing.
- **Grounded quotes.** The model must quote the document for every finding.
  The server then locates each quote in the source (tolerant of whitespace,
  smart quotes and case) and returns its exact position. Quotes that cannot be
  found are labelled *unverified* instead of being shown as fact.
- **Click to verify.** Each finding links to the clause, highlighted in place.
- **Ask the document.** Streaming chat that answers from the document and the
  review, in the language of the question.
- **PDF, Word and text upload**, three built-in sample documents, a shareable
  link for every report, and a print layout.
- **Works without an API key.** With no credentials, an offline rule-based
  engine provides the same interface, so the app can always be run and tested.

## How it works

```mermaid
flowchart LR
    U[Browser<br/>vanilla JS, no build step] -- "upload / paste" --> A
    subgraph Cloud Run
      A[FastAPI app] --> X[Extract text<br/>PDF · DOCX · TXT]
      X --> P{Provider}
      P --> G[Ground quotes<br/>locate each quote in the source]
    end
    P -- "streaming, JSON-schema output" --> M[(Claude or OpenAI)]
    G --> S[(Report store<br/>Cloud Storage / SQLite)]
    A -- "server-sent events" --> U
    K[Secret Manager] -. API key .-> A
```

1. **Extract.** Uploaded files are converted to text (`pypdf`, `python-docx`).
2. **Analyse.** The text is sent to the model with a fixed system prompt and a
   JSON schema; the model must return a structured review. The response is
   streamed, so the UI shows progress instead of a spinner.
3. **Ground.** Each quoted passage is matched against the source and mapped to
   character offsets. This step is deterministic code, not another model call.
4. **Store.** The report is saved under an unguessable id (`/r/<id>`), which
   makes it shareable without accounts.
5. **Chat.** Follow-up questions are answered with the document and the review
   as context (prompt-cached on Claude), streamed token by token.

More detail: [docs/architecture.md](docs/architecture.md).

| Click a finding to see its clause | Ask follow-up questions |
| --- | --- |
| ![The arbitration clause outlined in the source document](docs/img/clause.png) | ![A follow-up question answered in the chat panel](docs/img/chat.png) |

## Run it locally

Requires Python 3.10+.

```bash
make install        # creates .venv and installs dependencies
make run            # http://localhost:8000
```

With no credentials the app starts in **demo mode** (offline heuristic). To use
a real model, copy `.env.example` to `.env` and set one of:

```dotenv
ANTHROPIC_API_KEY=...     # Claude (default model: claude-opus-5-5)
OPENAI_API_KEY=...        # OpenAI (default model: gpt-4o-mini)
```

`LLM_PROVIDER=auto` (the default) picks whichever is configured. For Claude on
your own machine you can also sign in with `ant auth login` instead of using a
key. With Docker:

```bash
docker compose up --build     # http://localhost:8080
```

## Configuration

All configuration is through environment variables (see `.env.example`).

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto`, `claude`, `openai`, `vertex` or `demo` |
| `FINEPRINT_MODEL` | provider default | Model id override |
| `FINEPRINT_ANALYSIS_EFFORT` / `FINEPRINT_CHAT_EFFORT` | `medium` / `low` | Reasoning effort for Claude |
| `MAX_DOC_CHARS` | `120000` | Longest accepted document; longer ones are rejected, never silently cut |
| `MAX_UPLOAD_BYTES` | `8388608` | Largest accepted upload |
| `RATE_ANALYZE_PER_HOUR` / `RATE_CHAT_PER_HOUR` | `12` / `60` | Per-visitor limits |
| `DAILY_ANALYSIS_CAP` | `300` | Global daily budget backstop |
| `STORE_BACKEND` | `sqlite` | `sqlite`, `gcs` or `memory` |
| `DATA_DIR` / `GCS_BUCKET` | `./data` / – | Where reports are stored |
| `TRUSTED_PROXY_HOPS` | `0` | Proxies in front of the app (1 on Cloud Run) |

Invalid values stop the app at start-up with a message naming the variable.

## API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Liveness, version and active provider |
| `GET` | `/api/config` | Limits and provider, for the UI |
| `GET` | `/api/samples/{id}` | A sample document (`lease`, `tos`, `offer`) |
| `POST` | `/api/extract` | Multipart upload → extracted text |
| `POST` | `/api/analyze` | `{text, filename?}` → event stream: `status`, `progress`, `report` or `error` |
| `GET` | `/api/reports/{id}` | A stored report |
| `POST` | `/api/reports/{id}/chat` | `{question, history}` → event stream: `delta`, `done` or `error` |

The OpenAPI schema is served at `/openapi.json`.

## Project layout

```
app/
  main.py             HTTP layer: routes, streaming, limits, security headers
  llm.py              Provider interface + Claude provider (API and Vertex AI)
  openai_provider.py  OpenAI provider
  demo.py             Offline rule-based provider
  grounding.py        Locates model quotes in the source text
  extract.py          PDF / DOCX / text extraction
  prompts.py          System prompts
  schemas.py          Report schema (also sent to the model as JSON schema)
  store.py            Report storage: SQLite, Cloud Storage, memory
  ratelimit.py        Sliding-window limiter and daily cap
  static/             The web UI (HTML, CSS, one ES module)
tests/                70 tests, 96% coverage
tools/record_demo.py  Records the narrated demo video and screenshots from a running instance
docs/                 Architecture notes, slides, demo video, screenshots
infra/                Terraform and deploy scripts (see infra/README.md)
.gitlab-ci.yml        Pipeline: lint → test → build → deploy → verify
Dockerfile            Multi-stage, non-root production image
```

## Testing and code quality

```bash
make check          # ruff lint + format check + pytest with coverage
```

- 70 tests cover the HTTP API, streaming, quote grounding, file extraction,
  rate limiting, storage and both model providers. Provider tests replace the
  SDK client with a recording fake and assert on the exact request sent, so the
  suite never calls a real model and runs in about two seconds.
- Coverage is enforced at 90% in CI (currently 96%).
- `ruff` handles linting and formatting; configuration lives in `pyproject.toml`.

## Deployment and DevOps

Production runs on **Google Cloud Run**, defined entirely in code:

- **Terraform** (`infra/terraform`) creates the service, image repository,
  storage bucket and least-privilege service accounts. State is remote.
- **Cloud Build** builds the image from the `Dockerfile`; no local Docker needed.
- **One command** provisions an empty project: `./infra/scripts/provision.sh`.
  Another releases a new version and smoke-tests it: `./infra/scripts/deploy.sh`.
- **CI/CD** (`.gitlab-ci.yml`): lint (ruff, Terraform, Dockerfile) → tests with
  coverage and a dependency audit → image build → manual production deploy →
  automatic smoke test of the live URL. A GitHub Actions workflow mirrors the
  lint, test and container smoke-test stages.
- **Operations:** health probes, structured JSON logs with request ids,
  scale-to-zero, capped instances, per-visitor rate limits and a daily budget.

Full instructions, design decisions and teardown: [infra/README.md](infra/README.md).

## Security and privacy

- The API key lives only in Secret Manager and is injected at start-up. It is
  not in the repository, the image, Terraform state or logs.
- Document text is treated as data: it is fenced in the prompt, and the model
  is instructed to ignore any instructions inside it (prompt-injection defence).
- The UI never inserts model output as HTML; a strict Content-Security-Policy
  blocks inline scripts and third-party resources.
- Logs record sizes, timings and token counts, never document content.
- Reports are stored privately and deleted automatically after 30 days. Anyone
  with a report link can read that report, so do not share links to sensitive
  documents.

## Limitations

- FinePrint explains documents; **it is not legal advice** and does not replace
  a lawyer for anything important.
- Scanned PDFs without a text layer are not supported (no OCR).
- Rate limits are kept in memory per container, so they are approximate when
  more than one instance is running.
- Demo mode is a keyword heuristic for trying the interface; it does not
  understand the document.

## Built with

Python 3.12 · FastAPI · Pydantic · Anthropic and OpenAI Python SDKs · pypdf ·
python-docx · vanilla JavaScript and CSS · pytest · ruff · Docker · Terraform ·
Google Cloud Run, Cloud Build, Artifact Registry, Secret Manager and Cloud
Storage · GitLab CI and GitHub Actions.

As permitted by the assignment, AI coding tools were used to help write the
code, tests and infrastructure.

## Team

| Member | Contributions |
| --- | --- |
| Yan Li (yl6037) | Project idea, application, tests, infrastructure, deployment, documentation |

Presentation: [docs/FinePrint-presentation.pptx](docs/FinePrint-presentation.pptx) (the demo video is embedded on the last slide) · Demo: [docs/demo.mp4](docs/demo.mp4)
