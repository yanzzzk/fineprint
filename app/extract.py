"""Turn an uploaded file into plain text."""

from __future__ import annotations

import io
import re
from pathlib import PurePath

SUPPORTED_SUFFIXES = (".pdf", ".docx", ".txt", ".md")


class ExtractionError(ValueError):
    """The upload could not be turned into text; the message is safe to show."""


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _from_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("This PDF is password-protected. Remove the password and retry.")
        pages = [page.extract_text() or "" for page in reader.pages]
    except ExtractionError:
        raise
    except Exception as exc:
        # Uploads are untrusted and malformed files fail inside the parser in many
        # different ways; all of them mean the same thing to the person uploading.
        raise ExtractionError("This file could not be read as a PDF.") from exc
    return "\n\n".join(pages)


def _from_docx(data: bytes) -> str:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
        parts = [p.text for p in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    except Exception as exc:  # same reasoning as for PDFs
        raise ExtractionError("This file could not be read as a Word document.") from exc
    return "\n".join(parts)


def _from_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractionError("This file is not readable text.")  # pragma: no cover


def extract_text(filename: str, data: bytes) -> str:
    """Extract text from a PDF, DOCX or plain-text upload.

    Raises ``ExtractionError`` with a user-facing message when the type is
    unsupported or the file holds no extractable text (e.g. a scanned PDF).
    """
    suffix = PurePath(filename or "").suffix.lower()
    if suffix == ".pdf" or data[:5] == b"%PDF-":
        text = _from_pdf(data)
    elif suffix == ".docx":
        text = _from_docx(data)
    elif suffix in (".txt", ".md", ""):
        text = _from_text(data)
    else:
        raise ExtractionError(
            f"Unsupported file type {suffix!r}. Upload a PDF, Word (.docx) or text file."
        )
    text = _clean(text)
    if len(text) < 40:
        raise ExtractionError(
            "No readable text was found in this file. If it is a scanned document, "
            "paste the text in instead."
        )
    return text
