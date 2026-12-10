"""Check that every excerpt the model quotes really appears in the document.

Models occasionally "tidy" a quotation (straightening quotes, collapsing line
breaks, trimming a word). We therefore match on a normalised form of both
strings, then map the hit back to offsets in the original text so the UI can
highlight the exact passage. A quote that cannot be located gets no span and is
shown to the reader as unverified.
"""

from __future__ import annotations

import re

from .schemas import Analysis, Grounding, Span

# Typographic variants a model may "tidy" when copying a quote. Written as named
# escapes so the look-alike characters are visible in review.
_TRANSLATE = str.maketrans(
    {
        "\N{LEFT SINGLE QUOTATION MARK}": "'",
        "\N{RIGHT SINGLE QUOTATION MARK}": "'",
        "\N{LEFT DOUBLE QUOTATION MARK}": '"',
        "\N{RIGHT DOUBLE QUOTATION MARK}": '"',
        "\N{EN DASH}": "-",
        "\N{EM DASH}": "-",
        "\N{NO-BREAK SPACE}": " ",
    }
)
_ELLIPSIS = re.compile("\\s*(?:\\.{3,}|\N{HORIZONTAL ELLIPSIS})\\s*")
_MIN_FRAGMENT = 20


def _normalise(text: str) -> tuple[str, list[int]]:
    """Lower-case, unify punctuation, collapse whitespace.

    Returns the normalised string and, for each of its characters, the index of
    the character it came from in ``text``.
    """
    out: list[str] = []
    index: list[int] = []
    pending_space = False
    for i, ch in enumerate(text.translate(_TRANSLATE)):
        if ch.isspace():
            pending_space = bool(out)
            continue
        if pending_space:
            out.append(" ")
            index.append(i - 1)
            pending_space = False
        out.append(ch.lower())
        index.append(i)
    return "".join(out), index


def _find(needle: str, haystack: str, index: list[int]) -> Span | None:
    needle = needle.strip()
    if not needle:
        return None
    pos = haystack.find(needle)
    if pos < 0:
        return None
    return Span(start=index[pos], end=index[pos + len(needle) - 1] + 1)


def locate(quote: str, document: str, _cache: tuple[str, list[int]] | None = None) -> Span | None:
    """Return the span of ``quote`` in ``document``, or ``None`` if it is not there."""
    haystack, index = _cache or _normalise(document)
    needle, _ = _normalise(quote.strip().strip("\"'"))
    span = _find(needle, haystack, index)
    if span:
        return span
    # The model elided the middle ("first part ... last part"): accept the longest
    # fragment as long as it is substantial enough to be a real match.
    fragments = [f for f in _ELLIPSIS.split(needle) if len(f) >= _MIN_FRAGMENT]
    for fragment in sorted(fragments, key=len, reverse=True):
        span = _find(fragment, haystack, index)
        if span:
            return span
    return None


def ground(analysis: Analysis, document: str) -> Grounding:
    cache = _normalise(document)
    return Grounding(
        red_flags=[locate(flag.quote, document, cache) for flag in analysis.red_flags],
        key_terms=[locate(term.quote, document, cache) for term in analysis.key_terms],
    )
