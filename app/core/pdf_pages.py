"""Page-level edits to stored PDFs."""

import logging
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


class PageEditError(ValueError):
    """The requested page edit is not possible (bad page numbers, unreadable PDF)."""


def delete_pdf_pages(pdf_path: Path, pages: list[int]) -> int:
    """Remove pages (1-based) from a PDF in place and return the new page count.

    The original file is replaced, not kept: removing blank scans is meant to
    reclaim space. The rewrite drops objects only the removed pages used (on a
    scan, mostly the page image), recompresses streams and packs objects into
    object streams, so the file actually shrinks. The new file is written
    beside the old one and swapped in atomically, so a failure leaves the
    original untouched.
    """
    import pymupdf

    try:
        doc = pymupdf.open(pdf_path)
    except Exception as exc:
        raise PageEditError(f"Could not open PDF: {exc}") from exc

    try:
        if doc.needs_pass:
            raise PageEditError("PDF is encrypted and cannot be edited")

        page_count = len(doc)
        to_delete = sorted(set(pages))
        if not to_delete:
            raise PageEditError("No pages selected")
        out_of_range = [p for p in to_delete if p < 1 or p > page_count]
        if out_of_range:
            raise PageEditError(
                f"Page {out_of_range[0]} does not exist (the PDF has {page_count})"
            )
        if len(to_delete) >= page_count:
            raise PageEditError("Can't remove every page. Delete the document instead.")

        doc.delete_pages([p - 1 for p in to_delete])

        fd = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False, dir=pdf_path.parent
        )
        tmp_path = Path(fd.name)
        fd.close()
        try:
            doc.save(tmp_path, garbage=4, deflate=True, use_objstms=True)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        new_count = len(doc)
    finally:
        doc.close()

    tmp_path.replace(pdf_path)
    logger.info("Removed pages %s from %s", to_delete, pdf_path)
    return new_count


def extract_pdf_text(pdf_path: Path) -> str:
    """Extract text the same way OCR does (pdfminer, form feed between pages)."""
    from pdfminer.high_level import extract_text

    try:
        return extract_text(str(pdf_path)).strip()
    except Exception as exc:
        logger.warning("Text extraction failed for %s: %s", pdf_path, exc)
        return ""
