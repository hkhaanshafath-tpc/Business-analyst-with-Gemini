"""Structured text extraction from documents (PDF, DOCX, XLSX, PPTX, plain text).

Preserves document structure (headings, page/slide/sheet markers, in-order tables,
and PowerPoint speaker notes) and captures observability metadata (page count,
character count, partial-extraction status, warnings, and errors).

`extract_text(filename, content_type, data)` is kept backward-compatible and returns
`(text, raw_status)`. New callers should use `extract_document(...) -> ExtractionResult`.
"""

from dataclasses import dataclass, field
import io
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

TEXT_TYPES = (".txt", ".csv", ".md", ".json", ".xml", ".log", ".sql", ".html", ".htm", ".yaml", ".yml")

_HEADING_STYLE_RE = re.compile(r"^heading\s*([1-6])$", re.IGNORECASE)


@dataclass
class ExtractionResult:
    file_name: str
    content_type: str
    file_size_bytes: int
    text: str = ""
    # Normalized status: extracted | partial | empty | unsupported | failed
    status: str = "extracted"
    # Backward-compatible status: ok | unsupported | error: ...
    raw_status: str = "ok"
    extracted_chars: int = 0
    extracted_pages: int | None = None
    is_partial: bool = False
    is_truncated: bool = False
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def to_metadata(self) -> dict[str, Any]:
        return {
            "file_name": self.file_name,
            "content_type": self.content_type,
            "file_size_bytes": self.file_size_bytes,
            "extracted_chars": self.extracted_chars,
            "extracted_pages": self.extracted_pages,
            "extraction_status": self.status,
            "is_partial": self.is_partial,
            "is_truncated": self.is_truncated,
            "extraction_error": self.error,
            "warnings": list(self.warnings),
        }


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).replace("\r\n", " ").replace("\n", " ").replace("|", "/")
    return re.sub(r"\s+", " ", s).strip()


def _format_table_rows(rows: list[list[str]]) -> list[str]:
    """Render rows as a Markdown pipe table with a separator line after row 0."""
    cleaned = [[_clean_cell(c) for c in row] for row in rows if any(_clean_cell(c) for c in row)]
    if not cleaned:
        return []
    col_count = max(len(r) for r in cleaned)
    norm = [r + [""] * (col_count - len(r)) for r in cleaned]
    lines = ["| " + " | ".join(norm[0]) + " |"]
    if len(norm) >= 2:
        lines.append("| " + " | ".join(["---"] * col_count) + " |")
        for r in norm[1:]:
            lines.append("| " + " | ".join(r) + " |")
    return lines


def _extract_pdf(data: bytes) -> tuple[str, int, bool, list[str]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    total_pages = len(reader.pages)
    parts: list[str] = []
    empty_pages = 0
    failed_pages = 0
    warnings: list[str] = []

    for idx, page in enumerate(reader.pages, 1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception as exc:  # noqa: BLE001
            failed_pages += 1
            warnings.append(f"PDF page {idx} extraction error: {exc}")
            continue
        if not page_text:
            empty_pages += 1
            continue
        parts.append(f"## Page {idx}\n{page_text}")

    if empty_pages and total_pages:
        warnings.append(
            f"{empty_pages} of {total_pages} PDF page(s) had no extractable text (possibly scanned/image-only)."
        )
    is_partial = bool(failed_pages or (0 < empty_pages < total_pages))
    return "\n\n".join(parts), total_pages, is_partial, warnings


def _extract_docx(data: bytes) -> tuple[str, int | None, bool, list[str]]:
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    parts: list[str] = []
    warnings: list[str] = []
    page_breaks = 1

    # Walk body elements in exact document order so tables stay under their parent headings.
    for child in d.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, d)
            # Track explicit hard page breaks if present
            if child.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br[@{http://schemas.openxmlformats.org/wordprocessingml/2006/main}type='page']"):
                page_breaks += 1
            text = (p.text or "").strip()
            if not text:
                continue
            style_name = (getattr(p.style, "name", "") or "").strip()
            m = _HEADING_STYLE_RE.match(style_name)
            if m:
                level = min(4, int(m.group(1)))
                parts.append(f"{'#' * level} {text}")
            elif style_name.lower() == "title":
                parts.append(f"# {text}")
            else:
                parts.append(text)
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, d)
            rows = [[cell.text for cell in row.cells] for row in tbl.rows]
            tbl_lines = _format_table_rows(rows)
            if tbl_lines:
                parts.append("\n".join(tbl_lines))

    return "\n\n".join(parts), (page_breaks if page_breaks > 1 else None), False, warnings


def _extract_xlsx(data: bytes) -> tuple[str, int, bool, list[str]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: list[str] = []
    warnings: list[str] = []
    sheet_count = len(wb.worksheets)

    for ws in wb.worksheets:
        rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            if any(v is not None and str(v).strip() != "" for v in row):
                rows.append(["" if v is None else str(v) for v in row])
        if rows:
            tbl_lines = _format_table_rows(rows)
            parts.append(f"## Sheet: {ws.title}\n" + "\n".join(tbl_lines))
    try:
        wb.close()
    except Exception:  # noqa: BLE001
        pass
    return "\n\n".join(parts), sheet_count, False, warnings


def _collect_pptx_shapes(shapes, body_lines: list[str], tables: list[list[str]]) -> None:
    for shape in shapes:
        if hasattr(shape, "shapes"):
            try:
                _collect_pptx_shapes(shape.shapes, body_lines, tables)
            except Exception:  # noqa: BLE001
                pass
        if getattr(shape, "has_text_frame", False):
            for p in shape.text_frame.paragraphs:
                txt = (p.text or "").strip()
                if txt:
                    body_lines.append(txt)
        if getattr(shape, "has_table", False):
            rows = [[c.text for c in row.cells] for row in shape.table.rows]
            tbl_lines = _format_table_rows(rows)
            if tbl_lines:
                tables.append(tbl_lines)


def _extract_pptx(data: bytes) -> tuple[str, int, bool, list[str]]:
    warnings: list[str] = []
    try:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
        slide_count = len(prs.slides)
        parts: list[str] = []

        for idx, slide in enumerate(prs.slides, 1):
            title_text = ""
            if slide.shapes.title and getattr(slide.shapes.title, "text", None):
                title_text = re.sub(r"\s+", " ", slide.shapes.title.text).strip()
            heading = f"## Slide {idx}: {title_text}" if title_text else f"## Slide {idx}"

            body_lines: list[str] = []
            tables: list[list[str]] = []
            _collect_pptx_shapes(slide.shapes, body_lines, tables)
            # Avoid duplicating the slide title as the first body line
            if title_text and body_lines and body_lines[0] == title_text:
                body_lines = body_lines[1:]

            slide_blocks = [heading]
            if body_lines:
                slide_blocks.append("\n".join(body_lines))
            for tbl_lines in tables:
                slide_blocks.append("\n".join(tbl_lines))

            # Speaker notes often contain detailed functional/technical rules
            if getattr(slide, "has_notes_slide", False):
                try:
                    notes_tf = slide.notes_slide.notes_text_frame
                    notes_txt = (notes_tf.text if notes_tf else "").strip()
                    if notes_txt:
                        slide_blocks.append(f"### Slide {idx} Speaker Notes\n{notes_txt}")
                except Exception:  # noqa: BLE001
                    pass

            parts.append("\n\n".join(slide_blocks))

        return "\n\n".join(parts), slide_count, False, warnings
    except ImportError:
        # Built-in zero-dependency fallback for PPTX OpenXML
        import xml.etree.ElementTree as ET
        import zipfile

        ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        parts = []
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            slide_entries = [n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)]
            slide_entries.sort(key=lambda s: int(re.search(r"\d+", s).group(0)))
            slide_count = len(slide_entries)
            for idx, entry in enumerate(slide_entries, 1):
                slide_num = int(re.search(r"\d+", entry).group(0))
                root = ET.fromstring(z.read(entry))
                lines: list[str] = []
                tables: list[list[str]] = []

                for tbl in root.iter(f"{ns_a}tbl"):
                    rows = []
                    for tr in tbl.findall(f"{ns_a}tr"):
                        row_cells = []
                        for tc in tr.findall(f"{ns_a}tc"):
                            cell_txt = " ".join(
                                "".join(t.text or "" for t in p.iter(f"{ns_a}t")).strip()
                                for p in tc.iter(f"{ns_a}p")
                            ).strip()
                            row_cells.append(cell_txt)
                        rows.append(row_cells)
                    tbl_lines = _format_table_rows(rows)
                    if tbl_lines:
                        tables.append(tbl_lines)

                for p in root.iter(f"{ns_a}p"):
                    line = "".join(t.text or "" for t in p.iter(f"{ns_a}t")).strip()
                    if line:
                        lines.append(line)

                title = lines[0] if lines else ""
                heading = f"## Slide {idx}: {title}" if title else f"## Slide {idx}"
                body = lines[1:] if title and len(lines) > 1 else ([] if title else lines)
                blocks = [heading]
                if body:
                    blocks.append("\n".join(body))
                for tbl_lines in tables:
                    blocks.append("\n".join(tbl_lines))

                notes_entry = f"ppt/notesSlides/notesSlide{slide_num}.xml"
                if notes_entry in names:
                    try:
                        nroot = ET.fromstring(z.read(notes_entry))
                        nlines = [
                            "".join(t.text or "" for t in p.iter(f"{ns_a}t")).strip()
                            for p in nroot.iter(f"{ns_a}p")
                        ]
                        nlines = [ln for ln in nlines if ln and ln != str(slide_num)]
                        if nlines:
                            blocks.append(f"### Slide {idx} Speaker Notes\n" + "\n".join(nlines))
                    except Exception:  # noqa: BLE001
                        pass

                parts.append("\n\n".join(blocks))
        return "\n\n".join(parts), slide_count, False, warnings


def extract_document(
    filename: str,
    content_type: str,
    data: bytes,
    max_extracted_chars: int | None = None,
) -> ExtractionResult:
    """Extract text and rich structure/observability metadata from raw file bytes."""
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    raw_bytes = data or b""
    size_bytes = len(raw_bytes)

    res = ExtractionResult(
        file_name=filename or "unnamed",
        content_type=content_type or "",
        file_size_bytes=size_bytes,
    )

    if size_bytes == 0:
        res.status = "empty"
        res.raw_status = "ok"
        res.warnings.append("File is empty (0 bytes).")
        return res

    try:
        if name.endswith(".pdf") or "pdf" in ctype:
            text, pages, is_partial, warnings = _extract_pdf(raw_bytes)
        elif name.endswith(".docx") or "wordprocessingml" in ctype:
            text, pages, is_partial, warnings = _extract_docx(raw_bytes)
        elif name.endswith((".xlsx", ".xlsm")) or "spreadsheetml" in ctype:
            text, pages, is_partial, warnings = _extract_xlsx(raw_bytes)
        elif name.endswith(".pptx") or "presentationml" in ctype or "powerpoint" in ctype:
            text, pages, is_partial, warnings = _extract_pptx(raw_bytes)
        elif name.endswith(TEXT_TYPES) or ctype.startswith("text/") or "json" in ctype:
            text = raw_bytes.decode("utf-8", errors="replace")
            pages, is_partial, warnings = None, False, []
        else:
            res.status = "unsupported"
            res.raw_status = "unsupported"
            res.warnings.append(f"Unsupported file format: {filename} ({content_type or 'unknown MIME'})")
            return res
    except Exception as exc:  # noqa: BLE001 - never let one bad file break the run
        logger.warning("Failed to extract %s: %s", filename, exc)
        res.status = "failed"
        res.raw_status = f"error: {exc}"
        res.error = str(exc)
        res.warnings.append(f"Extraction failed: {exc}")
        return res

    res.extracted_pages = pages
    res.warnings.extend(warnings)

    if not text.strip():
        res.text = ""
        res.extracted_chars = 0
        res.status = "empty"
        res.raw_status = "ok"
        if not res.warnings:
            res.warnings.append("No extractable text content found in document.")
        return res

    orig_len = len(text)
    if max_extracted_chars and orig_len > max_extracted_chars:
        text = text[:max_extracted_chars]
        res.is_truncated = True
        is_partial = True
        res.warnings.append(
            f"Extracted text truncated from {orig_len} to {max_extracted_chars} chars by safety ceiling."
        )

    res.text = text
    res.extracted_chars = len(text)
    res.is_partial = is_partial
    res.status = "partial" if is_partial else "extracted"
    res.raw_status = "ok"
    return res


def extract_text(filename: str, content_type: str, data: bytes) -> tuple[str, str]:
    """Backward-compatible wrapper. Return (text, status) where status is 'ok',
    'unsupported', or 'error: ...'."""
    res = extract_document(filename, content_type, data)
    return res.text, res.raw_status
