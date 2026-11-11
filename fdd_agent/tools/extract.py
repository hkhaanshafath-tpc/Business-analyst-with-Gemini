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

        if name.endswith(TEXT_TYPES) or ctype.startswith("text/") or "json" in ctype:
            return data.decode("utf-8", errors="replace"), "ok"

        return "", "unsupported"
    except Exception as exc:  # noqa: BLE001 - never let one bad file break the run
        logger.warning("Failed to extract %s: %s", filename, exc)
        return "", f"error: {exc}"
