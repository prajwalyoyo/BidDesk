"""PDF text extraction with explicit limits and OCR-free failure messages."""

from __future__ import annotations

import io
import re

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 10


class PdfError(ValueError):
    """A buyer-correctable PDF problem."""


def extract_pdf_text(data: bytes) -> tuple[str, int]:
    """Return (text, page_count) for a text-layer PDF.

    Scanned, encrypted, empty and malformed PDFs are rejected with messages the
    UI can show directly. OCR is intentionally out of scope.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise PdfError("The uploaded file is empty.")
    if len(data) > MAX_PDF_BYTES:
        raise PdfError("PDF files must be 10 MB or smaller.")
    if not bytes(data[:5]) == b"%PDF-":
        raise PdfError("Only PDF quotation files are accepted.")
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise PdfError("Password-protected PDFs are not supported. Upload an unlocked copy.")
        pages = len(reader.pages)
        if pages == 0:
            raise PdfError("The PDF has no pages.")
        if pages > MAX_PDF_PAGES:
            raise PdfError(f"PDFs with more than {MAX_PDF_PAGES} pages are not supported.")
        parts = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                parts.append("")
    except PdfError:
        raise
    except Exception as exc:
        raise PdfError("The PDF could not be read. Upload a standard text-based PDF.") from exc
    text = "\n".join(parts).strip()
    if len(re.sub(r"\s+", "", text)) < 20:
        raise PdfError(
            "This PDF has no selectable text. Scanned or image-only quotes are not supported; "
            "upload a text-based PDF."
        )
    return text, pages
