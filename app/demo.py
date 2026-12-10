"""Offline stand-in for the model: a keyword heuristic with the same interface.

It exists so the app runs end to end with no API key (local development, CI,
a first deployment) and so tests are deterministic. It is pattern matching,
not understanding, and the UI labels it as "demo mode".
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from .schemas import Analysis, Category, ChatTurn, KeyTerm, RedFlag, Severity, normalise

MAX_QUOTE_CHARS = 300


@dataclass(frozen=True)
class Sentence:
    start: int
    text: str


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern[str]
    headline: str
    severity: Severity
    category: Category
    explanation: str
    suggestion: str


def _rule(
    pattern: str,
    headline: str,
    severity: Severity,
    category: Category,
    explanation: str,
    suggestion: str,
) -> Rule:
    return Rule(re.compile(pattern, re.I), headline, severity, category, explanation, suggestion)


RULES: tuple[Rule, ...] = (
    _rule(
        r"binding arbitration|\barbitrat",
        "Disputes go to private arbitration",
        "high",
        "dispute",
        "You give up the option of taking a dispute to court. Arbitration is private, "
        "hard to appeal, and its costs may fall on you.",
        "Ask for the right to use small-claims court and for the other side to pay "
        "arbitration fees.",
    ),
    _rule(
        r"class[- ]action|jury trial",
        "You waive a jury trial or class action",
        "high",
        "dispute",
        "You could not join other people with the same complaint, or have a jury hear your case.",
        "Ask to strike the waiver, or at least confirm you can bring individual claims in court.",
    ),
    _rule(
        r"(?:sell|share|disclose)[^.\n]{0,80}(?:personal (?:data|information)|your (?:data|"
        r"information|content))[^.\n]{0,80}third part",
        "Your personal data can go to third parties",
        "high",
        "privacy",
        "The other party may pass or sell your information to companies you have no "
        "relationship with.",
        "Ask which third parties receive your data and whether you can opt out.",
    ),
    _rule(
        r"enter[^.\n]{0,80}(?:without (?:prior )?notice|at any time)",
        "Entry without notice",
        "high",
        "restrictions",
        "The other party can come onto the property whenever it likes, without telling you first.",
        "Ask for at least 24 hours' written notice except in emergencies.",
    ),
    _rule(
        r"non-?compet|not (?:to )?compete",
        "Non-compete restriction",
        "high",
        "restrictions",
        "You may be barred from working for, or starting, a competing business for a "
        "period after you leave.",
        "Ask to narrow the duration, geography and scope, or to remove the clause.",
    ),
    _rule(
        r"early termination (?:fee|charge)|remaining (?:rent|balance|fees)[^.\n]{0,60}(?:due|owe|"
        r"payable)|all (?:rent|fees)[^.\n]{0,40}remaining",
        "Leaving early is expensive",
        "high",
        "money",
        "If you end the agreement before its term is up, you may owe a large lump sum.",
        "Ask for a capped early-termination fee, such as one or two months' payments.",
    ),
    _rule(
        r"(?:perpetual|irrevocable)[^.\n]{0,80}licen[cs]e|licen[cs]e[^.\n]{0,80}(?:perpetual|"
        r"irrevocable)",
        "Permanent licence over your content",
        "high",
        "privacy",
        "You grant rights over what you upload that last forever and that you cannot take back.",
        "Ask for the licence to end when you delete the content or close your account.",
    ),
    _rule(
        r"(?:may|reserves? the right to|can)\s+(?:modify|change|amend|increase|update)[^.\n]{0,100}"
        r"(?:at any time|without (?:prior )?notice|sole discretion)",
        "Terms can change without your agreement",
        "medium",
        "other",
        "The other party can rewrite the deal, including prices, after you have signed.",
        "Ask for advance written notice of changes and the right to cancel if you disagree.",
    ),
    _rule(
        r"automatic(?:ally)?\s+renew|auto-?renew",
        "Automatic renewal",
        "medium",
        "renewal",
        "The agreement renews itself unless you cancel in time, which can lock you in "
        "for another full term.",
        "Note the cancellation deadline now, and ask for a reminder before each renewal.",
    ),
    _rule(
        r"terminat[^.\n]{0,100}(?:at any time|without cause|for any reason|sole discretion|"
        r"without notice)",
        "The other side can end this at will",
        "medium",
        "termination",
        "The agreement can be ended on short or no notice, for no stated reason.",
        "Ask for the same right yourself, and for a minimum notice period.",
    ),
    _rule(
        r"non-?refundable|no refunds?",
        "Money you will not get back",
        "medium",
        "money",
        "A payment is kept by the other party no matter what happens later.",
        "Ask what the payment covers and whether it can be refunded or credited.",
    ),
    _rule(
        r"late (?:fee|charge|payment)",
        "Late fees",
        "medium",
        "money",
        "Paying even slightly late triggers extra charges, which can add up quickly.",
        "Ask for a grace period and a cap on total late fees.",
    ),
    _rule(
        r"indemnif|hold harmless",
        "You cover the other side's losses",
        "medium",
        "liability",
        "You may have to pay the other party's costs and legal fees if something goes "
        "wrong, even when it is not clearly your fault.",
        "Ask to limit this to losses caused by your own negligence.",
    ),
    _rule(
        r"limitation of liability|shall not be liable|not be liable|in no event",
        "Their liability to you is limited",
        "medium",
        "liability",
        "If the other party causes you a loss, what you can recover is capped or excluded.",
        "Ask for the cap to be raised and for carve-outs for negligence.",
    ),
    _rule(
        r"waive[sd]?\b[^.\n]{0,80}(?:right|claim)",
        "You waive legal rights",
        "medium",
        "liability",
        "You agree in advance to give up a right or a claim you would otherwise have.",
        "Ask exactly which rights are waived and whether the waiver can be removed.",
    ),
    _rule(
        r"(?:assign|belong)[^.\n]{0,100}(?:intellectual property|inventions|work product)|"
        r"(?:intellectual property|inventions|work product)[^.\n]{0,100}(?:assign|belong)",
        "Your work and inventions are assigned away",
        "medium",
        "restrictions",
        "What you create may belong to the other party, possibly including work done "
        "on your own time.",
        "Ask to exclude anything made outside work hours with your own equipment.",
    ),
    _rule(
        r"repay|reimburse the company|claw ?back",
        "Money may have to be paid back",
        "medium",
        "money",
        "A payment you receive can be reclaimed if you leave or a condition is not met.",
        "Ask for the repayment to shrink over time rather than being all-or-nothing.",
    ),
    _rule(
        r"\bat[- ]will\b",
        "At-will arrangement",
        "low",
        "termination",
        "Either side can end the relationship at any time without giving a reason.",
        "Ask whether any notice or severance applies if you are let go.",
    ),
    _rule(
        r'\bas[- ]is\b|"as is"',
        "Provided as-is, with no guarantees",
        "low",
        "liability",
        "The other party makes no promise that what you get works or is fit for your purpose.",
        "Ask for a basic warranty or a repair commitment in writing.",
    ),
)

_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(\"'“])")
_MONEY = re.compile(
    r"\$\s?\d[\d,]*(?:\.\d{1,2})?(?:\s?(?:per|a|/)\s?(?:month|year|day|hour|week))?", re.I
)
_DURATION = re.compile(
    r"\b(?:\d+|one|two|three|six|ten|twelve|fifteen|eighteen|thirty|sixty|ninety)\s*"
    r"(?:\(\d+\)\s*)?(?:day|week|month|year)s?\b'?(?:\s+(?:prior\s+)?(?:written\s+)?notice)?",
    re.I,
)
_DATE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|"
    r"December)\s+\d{1,2},\s+\d{4}\b"
)
_ROLE = re.compile(r"\(\s*(?:the\s+)?[\"“]([A-Z][A-Za-z ]{2,24})[\"”]\s*\)")
_MONEY_LABELS = (
    ("security deposit", "Security deposit"),
    ("deposit", "Deposit"),
    ("late fee", "Late fee"),
    ("late charge", "Late fee"),
    ("processing fee", "Processing fee"),
    ("administrative fee", "Administrative fee"),
    ("inactivity fee", "Inactivity fee"),
    ("signing bonus", "Signing bonus"),
    ("base salary", "Base salary"),
    ("rent", "Rent"),
    ("salary", "Salary"),
    ("bonus", "Bonus"),
    ("liab", "Liability cap"),
    ("fee", "Fee"),
    ("charge", "Charge"),
    ("price", "Price"),
    ("cost", "Cost"),
)
_NOT_PARTIES = frozenset({"premises", "agreement", "service", "services", "terms", "property"})
_DOC_TYPES = (
    ("Residential lease", r"\b(?:landlord|tenant|lease|premises)\b"),
    ("Employment offer", r"\b(?:employee|employer|employment|salary|offer of employment)\b"),
    ("Terms of service", r"terms of (?:service|use)|\bsubscription\b|\byour account\b"),
    ("Privacy policy", r"privacy policy|\bpersonal (?:data|information)\b"),
    ("Non-disclosure agreement", r"non-?disclosure|\bconfidential information\b"),
)
_GOOD = (
    (
        r"\d+\s*(?:\(\d+\)\s*)?days'?\s+(?:prior\s+)?(?:written\s+)?notice",
        "At least one clause requires advance notice before action is taken.",
    ),
    (r"(?<!non-)(?<!non)(?<!no )refund", "Refunds are mentioned in at least one situation."),
    (r"\bcure\b|remedy the (?:breach|default)", "There is time to fix a breach before penalties."),
    (r"either party may terminate", "Either side can end the agreement, not only the other party."),
    (r"\bexport\b|\bdelete your\b|opt[- ]out", "You can export or delete your data, or opt out."),
    (
        r"shall maintain|will maintain|in working order|habitab",
        "The other party commits to maintenance or habitability.",
    ),
)
_MISSING = {
    "Residential lease": (
        (
            r"return[^.\n]{0,60}deposit|deposit[^.\n]{0,80}return",
            "No deadline for returning the security deposit.",
        ),
        (r"\brepairs?\b|\bmaintain", "No statement of who is responsible for repairs."),
    ),
    "Terms of service": (
        (r"(?<!no )refund", "No refund policy is described."),
        (r"\bdelete\b|\berasure\b", "No way to delete your account or data is described."),
    ),
    "Employment offer": (
        (r"severance", "No severance terms."),
        (r"\bbenefits?\b|insurance", "No description of benefits."),
    ),
}
_STOPWORDS = frozenset(
    [
        "the",
        "and",
        "for",
        "are",
        "but",
        "not",
        "you",
        "your",
        "with",
        "this",
        "that",
        "have",
        "has",
        "from",
        "they",
        "will",
        "what",
        "when",
        "can",
        "how",
        "does",
        "did",
        "was",
        "were",
        "been",
        "being",
        "there",
        "their",
        "them",
        "then",
        "than",
        "into",
        "about",
        "which",
        "would",
        "could",
        "should",
        "any",
        "all",
        "get",
        "got",
        "out",
        "who",
        "whom",
        "why",
        "its",
        "our",
        "may",
        "must",
        "shall",
        "happens",
        "happen",
    ]
)


def split_sentences(text: str) -> list[Sentence]:
    """Split into sentences that are exact substrings of ``text`` (so quotes stay verbatim)."""
    sentences: list[Sentence] = []
    for line in re.finditer(r"[^\n]+", text):
        cursor = line.start()
        for part in _SPLIT.split(line.group()):
            start = text.index(part, cursor)
            cursor = start + len(part)
            if len(part.strip()) > 2:
                sentences.append(Sentence(start, part.strip()))
    return sentences


def _sentence_at(sentences: list[Sentence], offset: int) -> Sentence:
    best = sentences[0]
    for sentence in sentences:
        if sentence.start > offset:
            break
        best = sentence
    return best


def _clip(sentence: str, focus: int) -> str:
    """Shorten an over-long sentence to a window around ``focus``, on word boundaries."""
    if len(sentence) <= MAX_QUOTE_CHARS:
        return sentence
    start = max(0, min(focus - MAX_QUOTE_CHARS // 3, len(sentence) - MAX_QUOTE_CHARS))
    if start:
        start = sentence.find(" ", start) + 1
    end = min(len(sentence), start + MAX_QUOTE_CHARS)
    if end < len(sentence):
        end = sentence.rfind(" ", start, end)
    return sentence[start:end].strip()


def _quote(text: str, sentences: list[Sentence], match: re.Match[str]) -> str:
    sentence = _sentence_at(sentences, match.start())
    return _clip(sentence.text, match.start() - sentence.start)


def _best_match(
    pattern: re.Pattern[str], text: str, sentences: list[Sentence]
) -> re.Match[str] | None:
    """First match that sits in a full sentence; a bare heading is the fallback."""
    fallback = None
    for match in pattern.finditer(text):
        if len(_sentence_at(sentences, match.start()).text.split()) >= 6:
            return match
        fallback = fallback or match
    return fallback


def _document_type(text: str) -> str:
    scores = [(len(re.findall(pattern, text, re.I)), name) for name, pattern in _DOC_TYPES]
    count, name = max(scores)
    return name if count >= 2 else "Agreement"


def _money_label(sentence: str, position: int) -> str:
    """Name an amount after the nearest keyword before it (longest keyword wins ties)."""
    before = sentence[:position].lower()
    best, best_rank = "Amount", (-1, 0)
    for keyword, label in _MONEY_LABELS:
        at = before.rfind(keyword)
        if at >= 0 and (at + len(keyword), len(keyword)) > best_rank:
            best, best_rank = label, (at + len(keyword), len(keyword))
    return best


def _key_terms(text: str, sentences: list[Sentence]) -> list[KeyTerm]:
    terms: list[KeyTerm] = []
    seen: set[tuple[str, str]] = set()

    def add(label: str, match: re.Match[str]) -> None:
        value = re.sub(r"\s+", " ", match.group()).strip(" ,.;")
        if (label, value.lower()) in seen or len(terms) >= 8:
            return
        seen.add((label, value.lower()))
        terms.append(
            KeyTerm(label=label, value=value, detail="", quote=_quote(text, sentences, match))
        )

    for match in _MONEY.finditer(text):
        sentence = _sentence_at(sentences, match.start())
        add(_money_label(sentence.text, match.start() - sentence.start), match)
    for match in _DATE.finditer(text):
        context = _sentence_at(sentences, match.start()).text.lower()
        if re.search(r"commenc|begin|start", context):
            add("Start date", match)
        elif re.search(r"\bend|expir|terminat", context):
            add("End date", match)
        else:
            add("Date", match)
    for match in _DURATION.finditer(text):
        add("Notice period" if "notice" in match.group().lower() else "Time period", match)
    return terms


def _title(sentences: list[Sentence], fallback: str) -> str:
    title = next((s.text[:80] for s in sentences if len(s.text) > 8), fallback)
    return title.title() if title.isupper() else title


def _parties(text: str) -> list[str]:
    roles = (match.group(1).strip() for match in _ROLE.finditer(text))
    return list(dict.fromkeys(r for r in roles if r.lower() not in _NOT_PARTIES))[:4]


def analyse(text: str) -> Analysis:
    """Build a report from pattern matches. Deterministic for a given text."""
    sentences = split_sentences(text) or [Sentence(0, text.strip())]
    doc_type = _document_type(text)

    flags: list[RedFlag] = []
    for rule in RULES:
        match = _best_match(rule.pattern, text, sentences)
        if match:
            flags.append(
                RedFlag(
                    headline=rule.headline,
                    severity=rule.severity,
                    category=rule.category,
                    quote=_quote(text, sentences, match),
                    explanation=rule.explanation,
                    suggestion=rule.suggestion,
                )
            )
    flags = flags[:12]

    weights = {"high": 16, "medium": 8, "low": 3}
    score = min(95, sum(weights[flag.severity] for flag in flags))
    high = sum(flag.severity == "high" for flag in flags)
    words = len(text.split())

    if not flags:
        verdict = "The keyword scan found none of the clauses it looks for."
    elif high:
        verdict = f"{high} clause(s) could seriously cost you; read them before signing."
    else:
        verdict = "Nothing severe was matched, but several terms deserve a careful read."

    missing = [
        message
        for pattern, message in _MISSING.get(doc_type, ())
        if not re.search(pattern, text, re.I)
    ]
    if not re.search(r"governing law|governed by", text, re.I):
        missing.append("No governing-law clause saying whose rules apply.")

    analysis = Analysis(
        document_type=doc_type,
        doc_title=_title(sentences, doc_type),
        parties=_parties(text),
        summary=(
            f"This looks like a {doc_type.lower()} of about {words:,} words. "
            f"A keyword scan matched {len(flags)} clause(s) worth a closer look, "
            f"{high} of them high severity. "
            "This report was produced in demo mode by pattern matching, without the AI "
            "model, so it can miss issues and cannot judge context."
        ),
        verdict=verdict,
        risk_score=score,
        risk_level="low",  # recomputed from the score by normalise()
        key_terms=_key_terms(text, sentences),
        red_flags=flags,
        good_signs=[msg for pattern, msg in _GOOD if re.search(pattern, text, re.I)][:6],
        missing=missing[:6],
        questions=[flag.suggestion for flag in flags[:6]],
    )
    return normalise(analysis)


_SYNONYMS = {
    "raise": ("increas",),
    "hike": ("increas",),
    "leave": ("vacat", "terminat", "resign"),
    "quit": ("resign", "terminat"),
    "cancel": ("cancel", "terminat"),
    "fire": ("terminat",),
    "fired": ("terminat",),
    "sue": ("arbitrat", "court", "jury"),
    "court": ("arbitrat", "jury"),
    "cost": ("fee", "pay", "$"),
    "money": ("fee", "pay", "$"),
    "pets": ("pet",),
    "data": ("information", "content"),
    "privacy": ("personal", "information"),
}


def _keywords(question: str) -> set[str]:
    """Question words as 5-letter stems, widened with a few everyday synonyms."""
    stems: set[str] = set()
    for word in re.findall(r"[a-z]{3,}", question.lower()):
        if word in _STOPWORDS:
            continue
        stems.add(word[:5])
        stems.update(_SYNONYMS.get(word, ()))
    return stems


def answer(text: str, question: str) -> str:
    """Return the sentences that best match the question's rarer words."""
    sentences = [s for s in split_sentences(text) if len(s.text.split()) >= 5]
    lowered = [s.text.lower() for s in sentences]
    wanted = _keywords(question)
    # Words that appear in few sentences say more about relevance than common ones.
    weight = {}
    for stem in wanted:
        frequency = sum(stem in sentence for sentence in lowered)
        if frequency:
            weight[stem] = math.log(1 + len(sentences) / frequency)
    scored = []
    for position, sentence in enumerate(lowered):
        score = sum(value for stem, value in weight.items() if stem in sentence)
        if score:
            scored.append((-score, position, sentences[position].text))
    intro = "Demo mode answers by keyword search, not with the AI model."
    if not scored:
        return f"{intro}\n\nNo passage in the document shares words with your question."
    passages = "\n\n".join(f"> {_clip(s, 0)}" for _, _, s in sorted(scored)[:2])
    return f"{intro} The closest passages are:\n\n{passages}"


class DemoProvider:
    name = "demo"
    label = "Demo mode"
    model = "keyword-heuristic"

    def __init__(self, delay: float = 0.012) -> None:
        self._delay = delay

    async def analyze(self, document: str):  # -> AsyncIterator[AnalysisEvent]
        from .llm import Progress, Result

        analysis = analyse(document)
        total = len(analysis.model_dump_json())
        for step in range(1, 6):
            await asyncio.sleep(self._delay * 12)
            yield Progress(total * step // 5)
        yield Result(analysis)

    async def chat(
        self, document: str, analysis: Analysis, history: list[ChatTurn], question: str
    ) -> AsyncIterator[str]:
        for token in re.findall(r"\S+|\s+", answer(document, question)):
            if not token.isspace():
                await asyncio.sleep(self._delay)
            yield token
