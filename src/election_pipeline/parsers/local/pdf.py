"""One bounded PDF reader for every parser that reads a posted report (R-027).

A report is read only if it is a PDF, is not encrypted, has between one and ``max_pages`` pages
(each source sets its own), and its text stays within ``max_chars``; ``pages`` is the text of
each page, ``lines`` its lines with spaces collapsed and blank lines dropped.
"""

import io
import logging

from pypdf import PdfReader


def pages(
    raw,
    label,
    *,
    max_pages,
    max_chars,
    layout=False,
    first=None,
    titles=None,
    strict=False,
    max_bytes=None,
    max_stream=None,
):
    """The text of the PDF's pages: plain, or in layout mode (columns kept in place).

    ``first`` reads only that many pages. With ``titles``, pages are read only until every
    title has been seen on a page and one more page after it (a summary report's precinct
    pages after its summary are not needed). ``strict`` makes pypdf refuse a malformed file,
    ``max_bytes`` bounds the file and ``max_stream`` each page's content stream.
    """
    if not raw.startswith(b"%PDF-"):
        raise ValueError(f"{label}: not a PDF")
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError(f"{label}: PDF is too large")
    reader = PdfReader(io.BytesIO(raw), strict=strict)
    if reader.is_encrypted or not 1 <= len(reader.pages) <= max_pages:
        raise ValueError(f"{label}: PDF is encrypted or has an unexpected page count")
    wanted = set(titles or ())
    # Rotated headings (Camden's precinct pages) make pypdf warn once a line.
    logger = logging.getLogger("pypdf")
    level = logger.level
    logger.setLevel(logging.ERROR)
    found, seen, size = [], set(), 0
    try:
        for page in reader.pages[:first]:
            if max_stream is not None:
                content = page.get_contents()
                if content and len(content.get_data()) > max_stream:
                    raise ValueError(f"{label}: a PDF page exceeds its content-stream budget")
            text = (
                page.extract_text(extraction_mode="layout") if layout else page.extract_text()
            ) or ""
            size += len(text)
            if size > max_chars:
                raise ValueError(f"{label}: PDF text is too large")
            found.append(text)
            if wanted:
                if seen == wanted:
                    break
                seen |= {t for t in wanted if t in {" ".join(x.split()) for x in text.splitlines()}}
    finally:
        logger.setLevel(level)
    return found


def lines(raw, label, **options):
    """The PDF's lines: spaces collapsed, blank lines dropped (see ``pages`` for the options)."""
    text = "\n".join(pages(raw, label, **options))
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def created(raw):
    """The time the PDF says it was created, with its zone, or None (not a PDF, no creation time,
    or one without a zone: a time without a zone is not a time a bundle can order)."""
    if raw[:5] != b"%PDF-":
        return None
    metadata = PdfReader(io.BytesIO(raw)).metadata
    when = metadata.creation_date if metadata else None
    return when if when is not None and when.utcoffset() is not None else None
