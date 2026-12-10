"""Unit tests for the pure building blocks: grounding, limits, store, demo, config."""

from __future__ import annotations

import pytest
from conftest import collect, make_settings

from app import demo
from app.config import get_settings
from app.grounding import locate
from app.llm import Progress, Result
from app.ratelimit import DailyCap, SlidingWindowLimiter
from app.schemas import ANALYSIS_JSON_SCHEMA, Analysis, Report, risk_level_for
from app.store import MemoryStore, SQLiteStore, build_store, is_valid_id, new_report_id

DOC = (
    "1. RENT.  Tenant shall pay rent of $2,850 per month,\n"
    "due on the first day of each month.\n\n"
    "2. ACCESS. Landlord “may enter” the Premises at any time without notice."
)

# ------------------------------------------------------------------ grounding


def test_locate_finds_an_exact_quote():
    span = locate("Tenant shall pay rent of $2,850 per month", DOC)
    assert DOC[span.start : span.end] == "Tenant shall pay rent of $2,850 per month"


def test_locate_tolerates_whitespace_case_and_quote_style():
    # Line break in the source, straight quotes and different case in the quote.
    span = locate("per month, due on the FIRST day", DOC)
    assert DOC[span.start : span.end] == "per month,\ndue on the first day"
    span = locate('Landlord "may enter" the Premises', DOC)
    assert DOC[span.start : span.end] == "Landlord “may enter” the Premises"


def test_locate_accepts_the_longest_fragment_of_an_elided_quote():
    span = locate("Tenant shall pay rent of $2,850 ... at any time without notice", DOC)
    assert DOC[span.start : span.end] == "Tenant shall pay rent of $2,850"


def test_locate_rejects_text_that_is_not_in_the_document():
    assert locate("Tenant shall pay rent of $9,999 per month", DOC) is None
    assert locate("", DOC) is None
    assert locate("rent ... notice", DOC) is None  # fragments too short to trust


# ------------------------------------------------------------------ limits


def test_sliding_window_blocks_then_recovers():
    now = [0.0]
    limiter = SlidingWindowLimiter(limit=2, window_seconds=60, clock=lambda: now[0])
    assert limiter.check("a").allowed
    assert limiter.check("a").allowed
    blocked = limiter.check("a")
    assert not blocked.allowed and 0 < blocked.retry_after <= 61
    assert limiter.check("b").allowed  # other clients are unaffected
    now[0] = 61
    assert limiter.check("a").allowed


def test_limiters_can_be_disabled():
    assert all(SlidingWindowLimiter(0, 60).check("a").allowed for _ in range(50))
    assert all(DailyCap(0).check().allowed for _ in range(50))


def test_daily_cap_resets_at_midnight_utc():
    now = [86_400 * 10 + 5.0]
    cap = DailyCap(1, clock=lambda: now[0])
    assert cap.check().allowed
    assert not cap.check().allowed
    now[0] += 86_400
    assert cap.check().allowed


# ------------------------------------------------------------------ store


def _report(report_id: str) -> Report:
    analysis = demo.analyse(DOC)
    return Report(
        id=report_id,
        created_at="2026-12-10T00:00:00+00:00",
        filename=None,
        char_count=len(DOC),
        provider="demo",
        model="keyword-heuristic",
        analysis=analysis,
        grounding={"red_flags": [None] * len(analysis.red_flags), "key_terms": []},
        document_text=DOC,
    )


def test_sqlite_store_round_trips_and_persists(tmp_path):
    path = tmp_path / "nested" / "fineprint.db"
    report = _report(new_report_id())
    SQLiteStore(path).save(report)
    reopened = SQLiteStore(path)  # a fresh instance reads the same file
    assert reopened.get(report.id) == report
    assert reopened.get("missing") is None


def test_memory_store_and_ids():
    store = MemoryStore()
    report = _report(new_report_id())
    store.save(report)
    assert store.get(report.id) == report
    assert is_valid_id(report.id)
    assert not is_valid_id("../etc/passwd") and not is_valid_id("short")
    assert new_report_id() != new_report_id()


def test_build_store_picks_the_configured_backend(tmp_path):
    assert build_store(make_settings(store_backend="memory")).name == "memory"
    assert build_store(make_settings(store_backend="sqlite", data_dir=tmp_path)).name == "sqlite"
    with pytest.raises(ValueError, match="GCS_BUCKET"):
        build_store(make_settings(store_backend="gcs", gcs_bucket=""))


# ------------------------------------------------------------------ demo provider


def test_demo_analysis_is_deterministic_and_quotes_verbatim(lease):
    first, second = demo.analyse(lease), demo.analyse(lease)
    assert first == second
    assert first.document_type == "Residential lease"
    assert first.parties == ["Landlord", "Tenant"]
    headlines = {flag.headline for flag in first.red_flags}
    assert {"Entry without notice", "Automatic renewal", "Late fees"} <= headlines
    assert all(flag.quote in lease for flag in first.red_flags)
    assert all(term.quote in lease for term in first.key_terms)
    severities = [flag.severity for flag in first.red_flags]
    assert severities == sorted(severities, key=["high", "medium", "low"].index)


def test_demo_flags_use_a_sentence_not_a_bare_heading(lease):
    late = next(f for f in demo.analyse(lease).red_flags if f.headline == "Late fees")
    assert late.quote.startswith("If rent is not received")


def test_demo_handles_plain_text_without_matches():
    analysis = demo.analyse("We met for coffee and talked about the weather for a while today.")
    assert analysis.red_flags == [] and analysis.risk_score == 0
    assert analysis.risk_level == "low"


def test_demo_clips_very_long_sentences():
    text = (
        "The tenant " + "really " * 120 + "agrees to binding arbitration " + "always " * 80 + "ok."
    )
    quote = demo.analyse(text).red_flags[0].quote
    assert len(quote) <= demo.MAX_QUOTE_CHARS and quote in text and "arbitration" in quote


def test_demo_answers_prefer_the_rarest_matching_words(lease):
    assert "No pets are permitted" in demo.answer(lease, "Can I have pets?")
    assert "shares words" in demo.answer(lease, "zzzz qqqq?")


def test_demo_provider_streams_progress_then_result(lease):
    events = collect(demo.DemoProvider(delay=0).analyze(lease))
    assert all(isinstance(event, Progress) for event in events[:-1])
    assert isinstance(events[-1], Result)
    chunks = collect(demo.DemoProvider(delay=0).chat(lease, events[-1].analysis, [], "pets?"))
    assert "pets" in "".join(chunks)


# ------------------------------------------------------------------ schema + config


def test_schema_meets_structured_output_rules():
    """Every object forbids extras and requires all fields; no unsupported keywords."""
    unsupported = {"minimum", "maximum", "minLength", "maxLength", "multipleOf", "title"}

    def walk(node, in_properties=False):
        if isinstance(node, dict):
            if not in_properties:
                assert not unsupported & node.keys(), node.keys()
                if node.get("type") == "object":
                    assert node["additionalProperties"] is False
                    assert set(node["required"]) == set(node["properties"])
            for key, value in node.items():
                walk(value, in_properties=key in ("properties", "$defs"))
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(ANALYSIS_JSON_SCHEMA)
    assert "red_flags" in ANALYSIS_JSON_SCHEMA["properties"]


def test_analysis_clamps_score_and_derives_level():
    base = demo.analyse(DOC).model_dump()
    assert Analysis.model_validate({**base, "risk_score": 250}).risk_score == 100
    assert Analysis.model_validate({**base, "risk_score": -5}).risk_score == 0
    assert [risk_level_for(s) for s in (0, 34, 35, 64, 65, 100)] == [
        "low", "low", "moderate", "moderate", "high", "high",
    ]  # fmt: skip


def test_settings_read_and_validate_the_environment(monkeypatch):
    monkeypatch.setenv("FINEPRINT_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("MAX_DOC_CHARS", "5000")
    get_settings.cache_clear()
    settings = get_settings()
    assert (settings.model, settings.max_doc_chars) == ("claude-haiku-5-5", 5000)

    for name, value in (("MAX_DOC_CHARS", "lots"), ("LLM_PROVIDER", "gpt")):
        monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        with pytest.raises(ValueError, match=name):
            get_settings()
        monkeypatch.delenv(name)
    get_settings.cache_clear()
