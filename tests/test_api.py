"""End-to-end tests of the HTTP API, using the offline demo provider."""

from __future__ import annotations

import io

import docx
from conftest import analyze, parse_sse

from app.llm import LLMError


def make_pdf(text: str) -> bytes:
    """A minimal one-page PDF containing ``text`` (no parentheses allowed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


# ------------------------------------------------------------------ meta


def test_health_and_config(client):
    assert client.get("/health").json()["status"] == "ok"
    config = client.get("/api/config").json()
    assert config["provider"] == "demo"
    assert config["ai_enabled"] is False
    assert {s["id"] for s in config["samples"]} == {"lease", "tos", "offer"}


def test_samples(client):
    sample = client.get("/api/samples/lease").json()
    assert "RESIDENTIAL LEASE" in sample["text"]
    assert client.get("/api/samples/nope").status_code == 404


def test_frontend_is_served_with_security_headers(client):
    for path in ("/", "/r/some-report-id"):
        response = client.get(path)
        assert response.status_code == 200
        assert "FinePrint" in response.text
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["x-request-id"]
    assert client.get("/static/app.js").status_code == 200


# ------------------------------------------------------------------ analysis


def test_analyze_streams_progress_then_a_stored_report(client, lease):
    response = client.post("/api/analyze", json={"text": lease})
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    names = [name for name, _ in events]
    assert names[0] == "status"
    assert "progress" in names
    assert names[-1] == "report"

    report = events[-1][1]
    assert report["analysis"]["risk_level"] == "high"
    assert report["char_count"] == len(lease.strip())
    # The same report is retrievable by its id (this is what share links use).
    stored = client.get(f"/api/reports/{report['id']}").json()
    assert stored == report


def test_every_grounded_quote_points_at_its_exact_source_text(client, lease):
    report = analyze(client, lease)
    text = report["document_text"]
    flags = report["analysis"]["red_flags"]
    spans = report["grounding"]["red_flags"]
    assert flags and len(flags) == len(spans)
    for flag, span in zip(flags, spans, strict=True):
        assert span is not None
        assert text[span["start"] : span["end"]] == flag["quote"]


def test_analyze_rejects_bad_input(client, make_client):
    assert client.post("/api/analyze", json={"text": "too short"}).status_code == 422
    assert client.post("/api/analyze", json={}).status_code == 422
    small = make_client(max_doc_chars=100)
    response = small.post("/api/analyze", json={"text": "word " * 100})
    assert response.status_code == 413
    assert "limit is 100" in response.json()["detail"]


def test_analyze_is_rate_limited_per_client(make_client, lease):
    limited = make_client(rate_analyze_per_hour=2)
    assert limited.post("/api/analyze", json={"text": lease}).status_code == 200
    assert limited.post("/api/analyze", json={"text": lease}).status_code == 200
    blocked = limited.post("/api/analyze", json={"text": lease})
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_rate_limit_keys_on_the_trusted_forwarded_address(make_client, lease):
    limited = make_client(rate_analyze_per_hour=1, trusted_proxy_hops=1)

    def post(forwarded_for: str) -> int:
        headers = {"X-Forwarded-For": forwarded_for}
        return limited.post("/api/analyze", json={"text": lease}, headers=headers).status_code

    assert post("10.0.0.1") == 200
    assert post("10.0.0.2") == 200  # a different client has its own budget
    # Forging the left-hand entries does not help: only the last hop is trusted.
    assert post("6.6.6.6, 10.0.0.1") == 429


def test_daily_cap_applies_across_clients(make_client, lease):
    capped = make_client(daily_analysis_cap=1)
    assert capped.post("/api/analyze", json={"text": lease}).status_code == 200
    assert capped.post("/api/analyze", json={"text": lease}).status_code == 429


def test_provider_failure_is_reported_as_an_error_event(make_client, lease):
    class Failing:
        name, model = "claude", "claude-opus-5-5"

        async def analyze(self, document):
            raise LLMError("The AI service is busy right now.", 429)
            yield  # pragma: no cover  (makes this an async generator)

        async def chat(self, document, analysis, history, question):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    failing = make_client(provider=Failing())
    events = parse_sse(failing.post("/api/analyze", json={"text": lease}).text)
    assert events[-1] == ("error", {"message": "The AI service is busy right now."})


def test_unknown_reports_are_404(client):
    assert client.get("/api/reports/doesnotexist1234").status_code == 404
    assert client.get("/api/reports/bad!id").status_code == 404


# ------------------------------------------------------------------ chat


def test_chat_streams_an_answer_grounded_in_the_document(client, lease):
    report = analyze(client, lease)
    response = client.post(
        f"/api/reports/{report['id']}/chat",
        json={"question": "Can the landlord raise my rent when the lease renews?", "history": []},
    )
    events = parse_sse(response.text)
    assert events[-1][0] == "done"
    answer = "".join(data["text"] for name, data in events if name == "delta")
    assert "increase the rent by up to 12%" in answer


def test_chat_validates_input(client, make_client, lease):
    report = analyze(client, lease)
    url = f"/api/reports/{report['id']}/chat"
    assert client.post(url, json={"question": "   "}).status_code == 422
    assert client.post(url, json={"question": "x" * 5000}).status_code == 413
    long_history = [{"role": "user", "content": "y" * 30_000}] * 2
    assert client.post(url, json={"question": "hi?", "history": long_history}).status_code == 413
    missing = client.post("/api/reports/doesnotexist1234/chat", json={"question": "hi?"})
    assert missing.status_code == 404


def test_chat_is_rate_limited(make_client, lease):
    limited = make_client(rate_chat_per_hour=1)
    report = analyze(limited, lease)
    url = f"/api/reports/{report['id']}/chat"
    assert limited.post(url, json={"question": "Any pets?"}).status_code == 200
    assert limited.post(url, json={"question": "Any pets?"}).status_code == 429


def test_chat_crash_is_reported_without_leaking_details(make_client, lease):
    class Flaky:
        name, model = "demo", "x"

        def __init__(self, inner):
            self.analyze = inner.analyze

        async def chat(self, document, analysis, history, question):
            raise RuntimeError("secret internal detail")
            yield  # pragma: no cover

    from app.demo import DemoProvider

    flaky = make_client(provider=Flaky(DemoProvider(delay=0)))
    report = analyze(flaky, lease)
    body = flaky.post(f"/api/reports/{report['id']}/chat", json={"question": "hi?"}).text
    events = parse_sse(body)
    assert events[-1][0] == "error"
    assert "secret" not in body


# ------------------------------------------------------------------ uploads


def test_extract_text_pdf_and_docx(client, lease):
    as_text = client.post("/api/extract", files={"file": ("lease.txt", lease.encode())})
    assert as_text.status_code == 200
    assert as_text.json()["text"].startswith("RESIDENTIAL LEASE AGREEMENT")

    sentence = "Tenant shall pay rent of 2850 dollars per month on the first day of each month."
    as_pdf = client.post("/api/extract", files={"file": ("lease.pdf", make_pdf(sentence))})
    assert as_pdf.status_code == 200, as_pdf.text
    assert "Tenant shall pay rent" in as_pdf.json()["text"]

    document = docx.Document()
    document.add_paragraph(sentence)
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Deposit"
    table.rows[0].cells[1].text = "5700"
    buffer = io.BytesIO()
    document.save(buffer)
    as_docx = client.post("/api/extract", files={"file": ("lease.docx", buffer.getvalue())})
    assert as_docx.status_code == 200
    assert "Deposit | 5700" in as_docx.json()["text"]


def test_extract_rejects_what_it_cannot_read(client, make_client):
    def upload(name: str, data: bytes, target=client) -> int:
        return target.post("/api/extract", files={"file": (name, data)}).status_code

    assert upload("photo.png", b"\x89PNG....") == 422  # unsupported type
    assert upload("empty.txt", b"hi") == 422  # nothing to analyse
    assert upload("broken.pdf", b"%PDF-1.4 this is not really a pdf") == 422
    assert upload("broken.docx", b"not a zip archive") == 422
    assert upload("big.txt", b"a" * 2048, make_client(max_upload_bytes=1024)) == 413
