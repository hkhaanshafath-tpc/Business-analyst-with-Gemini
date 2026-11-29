"""Extract plain text from attachment bytes (PDF, DOCX, XLSX, PPTX-less, text)."""

import io
import logging

logger = logging.getLogger(__name__)

TEXT_TYPES = (".txt", ".csv", ".md", ".json", ".xml", ".log", ".sql", ".html", ".htm", ".yaml", ".yml")


def extract_text(filename: str, content_type: str, data: bytes) -> tuple[str, str]:
    """Return (text, status). status is 'ok', 'unsupported' or 'error: ...'."""
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    try:
        if name.endswith(".pdf") or "pdf" in ctype:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            return "\n".join((p.extract_text() or "") for p in reader.pages), "ok"

        if name.endswith(".docx") or "wordprocessingml" in ctype:
            import docx

            d = docx.Document(io.BytesIO(data))
            parts = [p.text for p in d.paragraphs if p.text.strip()]
            for table in d.tables:
                for row in table.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
            return "\n".join(parts), "ok"

        if name.endswith((".xlsx", ".xlsm")) or "spreadsheetml" in ctype:
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            parts = []
            for ws in wb.worksheets:
                parts.append(f"## Sheet: {ws.title}")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        parts.append(" | ".join("" if v is None else str(v) for v in row))
            return "\n".join(parts), "ok"

        if name.endswith(".pptx") or "presentationml" in ctype or "powerpoint" in ctype:
            try:
                from pptx import Presentation

                prs = Presentation(io.BytesIO(data))
                parts = []
                for idx, slide in enumerate(prs.slides, 1):
                    parts.append(f"## Slide {idx}")
                    for shape in slide.shapes:
                        if shape.has_text_frame:
                            for p in shape.text_frame.paragraphs:
                                if p.text.strip():
                                    parts.append(p.text.strip())
                        if shape.has_table:
                            for row in shape.table.rows:
                                parts.append(" | ".join(c.text.strip() for c in row.cells))
                return "\n".join(parts), "ok"
            except ImportError:
                # Built-in zero-dependency fallback for PPTX OpenXML
                import re
                import xml.etree.ElementTree as ET
                import zipfile

                parts = []
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    slide_entries = [n for n in z.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)]
                    slide_entries.sort(key=lambda s: int(re.search(r"\d+", s).group(0)))
                    for idx, entry in enumerate(slide_entries, 1):
                        parts.append(f"## Slide {idx}")
                        root = ET.fromstring(z.read(entry))
                        for p in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}p"):
                            line = "".join(
                                t.text or "" for t in p.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t")
                            ).strip()
                            if line:
                                parts.append(line)
                return "\n".join(parts), "ok"

        if name.endswith(TEXT_TYPES) or ctype.startswith("text/") or "json" in ctype:
            return data.decode("utf-8", errors="replace"), "ok"


        return "", "unsupported"
    except Exception as exc:  # noqa: BLE001 - never let one bad file break the run
        logger.warning("Failed to extract %s: %s", filename, exc)
        return "", f"error: {exc}"
