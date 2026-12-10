"""Data shapes shared by the model layer, the API and the store.

``Analysis`` is what the model must return. Its JSON Schema is sent to the
Claude API as a structured-output format, so every object forbids extra
properties and no field uses a constraint the API cannot enforce
(numeric ranges are clamped in code instead).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["high", "medium", "low"]
Category = Literal[
    "money",
    "termination",
    "renewal",
    "liability",
    "privacy",
    "dispute",
    "restrictions",
    "other",
]
RiskLevel = Literal["low", "moderate", "high"]

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KeyTerm(_Strict):
    label: str = Field(description="Short name of the term, e.g. 'Monthly rent'.")
    value: str = Field(description="The concrete value, e.g. '$2,850' or '12 months'.")
    detail: str = Field(description="One short sentence of context. Empty string if none.")
    quote: str = Field(description="Verbatim excerpt from the document that states this term.")


class RedFlag(_Strict):
    headline: str = Field(description="5-10 word name for the issue.")
    severity: Severity
    category: Category
    quote: str = Field(description="Verbatim excerpt of the clause, copied exactly.")
    explanation: str = Field(description="What it means in plain English and why it matters.")
    suggestion: str = Field(description="What the reader could ask for or do about it.")


class Analysis(_Strict):
    document_type: str = Field(description="e.g. 'Residential lease', 'Terms of service'.")
    doc_title: str = Field(description="Short human title for this document.")
    parties: list[str] = Field(description="Who is bound by the document.")
    summary: str = Field(description="3-5 sentence plain-English summary.")
    verdict: str = Field(description="One-sentence bottom line for the reader.")
    risk_score: int = Field(description="0 (harmless) to 100 (do not sign as written).")
    risk_level: RiskLevel
    key_terms: list[KeyTerm]
    red_flags: list[RedFlag]
    good_signs: list[str] = Field(description="Clauses that protect the reader.")
    missing: list[str] = Field(description="Protections one would expect but that are absent.")
    questions: list[str] = Field(description="Questions to ask before signing.")

    @field_validator("risk_score")
    @classmethod
    def _clamp_score(cls, value: int) -> int:
        return max(0, min(100, value))


def risk_level_for(score: int) -> RiskLevel:
    if score >= 65:
        return "high"
    if score >= 35:
        return "moderate"
    return "low"


def normalise(analysis: Analysis) -> Analysis:
    """Make derived fields consistent: level follows score, flags sorted by severity."""
    flags = sorted(analysis.red_flags, key=lambda f: SEVERITY_ORDER[f.severity])
    return analysis.model_copy(
        update={"risk_level": risk_level_for(analysis.risk_score), "red_flags": flags}
    )


def _strip_titles(node: Any, *, in_properties: bool = False) -> Any:
    """Drop pydantic's cosmetic ``title`` annotations (but never a property named 'title')."""
    if isinstance(node, dict):
        return {
            key: _strip_titles(value, in_properties=(key in ("properties", "$defs")))
            for key, value in node.items()
            if in_properties or key != "title"
        }
    if isinstance(node, list):
        return [_strip_titles(item) for item in node]
    return node


ANALYSIS_JSON_SCHEMA: dict[str, Any] = _strip_titles(Analysis.model_json_schema())


# ---------------------------------------------------------------- API shapes


class Span(BaseModel):
    """Character offsets of a quote inside the stored document text."""

    start: int
    end: int


class Grounding(BaseModel):
    """Where each quoted excerpt was found in the source (``None`` = not found)."""

    red_flags: list[Span | None]
    key_terms: list[Span | None]


class Report(BaseModel):
    id: str
    created_at: str
    filename: str | None
    char_count: int
    provider: str
    model: str
    analysis: Analysis
    grounding: Grounding
    document_text: str


class AnalyzeRequest(BaseModel):
    text: str
    filename: str | None = Field(default=None, max_length=200)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    question: str
    history: list[ChatTurn] = Field(default_factory=list)
