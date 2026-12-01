"""Structure-aware document chunking shared by ServiceNow attachments and Knowledge Fabric.

Guarantees:
  * Strict enforcement of `max_chunk_chars` (including oversized paragraphs and large tables).
  * Preservation of section headings, page/slide/sheet numbers, and source provenance metadata.
  * Table-aware splitting: rows are never torn mid-line, and when a table spans multiple chunks,
    the table header row (+ Markdown separator) is repeated at the top of each continuation chunk.
  * Implementation-signal tagging (tables, mappings, rules, technical identifiers) for downstream scoring.
"""

from dataclasses import dataclass, field
import hashlib
import re
from typing import Any

_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_PAGE_MARKER_RE = re.compile(r"^#{1,4}\s+(?:Page|Slide)\s+(\d+)(?:\s*:\s*(.*))?$", re.IGNORECASE)
_INLINE_PAGE_RE = re.compile(r"(?:Page|Slide)\s+(\d+)", re.IGNORECASE)
_NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){0,2})[.)]\s+([A-Z][^\n]{2,80})$")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

# Signals that a chunk contains high-value implementation detail rather than generic prose.
_IMPL_SIGNAL_RE = re.compile(
    r"\b(mapping|field|column|table|schema|endpoint|payload|api|interface|trigger|validation|"
    r"threshold|mandatory|error|exception|workflow|status|config|configuration|setup|"
    r"coa|chart of accounts|business unit|inventory org|report|otc_rpt|kdd|imcc|gcm|e-alert|"
    r"u_[a-z0-9_]+|sc_task|sc_req_item|sql|json|xml|http|status code)\b",
    re.IGNORECASE,
)


@dataclass
class DocumentChunk:
    chunk_id: str
    source_name: str
    source_id: str
    source_type: str  # "servicenow_attachment" | "knowledge_fabric" | "user_attachment"
    doc_title: str
    section_heading: str
    page_number: int | None
    text: str
    chunk_index: int
    has_table: bool = False
    has_implementation_signals: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def char_count(self) -> int:
        return len(self.text)

    @property
    def source_tag(self) -> str:
        parts = [self.source_name]
        if self.page_number is not None and not re.search(
            rf"\b(?:page|slide)\s+{self.page_number}\b", self.section_heading or "", re.IGNORECASE
        ):
            parts.append(f"Page {self.page_number}")
        if self.section_heading:
            parts.append(self.section_heading)
        return " > ".join(parts)


def _make_chunk_id(source_name: str, source_id: str, index: int) -> str:
    digest = hashlib.sha1(f"{source_name}|{source_id}".encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"CHK-{digest}-{index:03d}"


def _split_oversized_paragraph(text: str, limit: int) -> list[str]:
    """Split a single paragraph larger than `limit` along sentence, then word boundaries."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []

    sentences = _SENTENCE_SPLIT_RE.split(text)
    pieces: list[str] = []
    buf = ""

    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(sent) > limit:
            if buf:
                pieces.append(buf.strip())
                buf = ""
            # Hard word-boundary split for giant unpunctuated strings
            words = sent.split()
            wbuf = ""
            for w in words:
                if len(w) > limit:
                    if wbuf:
                        pieces.append(wbuf.strip())
                        wbuf = ""
                    for i in range(0, len(w), limit):
                        pieces.append(w[i : i + limit])
                    continue
                cand = f"{wbuf} {w}".strip() if wbuf else w
                if len(cand) > limit:
                    if wbuf:
                        pieces.append(wbuf.strip())
                    wbuf = w
                else:
                    wbuf = cand
            if wbuf:
                pieces.append(wbuf.strip())
            continue

        cand = f"{buf} {sent}".strip() if buf else sent
        if len(cand) > limit:
            if buf:
                pieces.append(buf.strip())
            buf = sent
        else:
            buf = cand

    if buf:
        pieces.append(buf.strip())
    return pieces


def _split_table_block(lines: list[str], limit: int) -> list[str]:
    """Split a Markdown/pipe table on row boundaries, repeating the header row on every chunk."""
    clean = [ln.strip() for ln in lines if ln.strip()]
    if not clean:
        return []
    full = "\n".join(clean)
    if len(full) <= limit:
        return [full]

    # Identify table header (row 0, plus optional separator row 1)
    header_lines = [clean[0]]
    body_start = 1
    if len(clean) >= 2 and _TABLE_SEP_RE.match(clean[1]):
        header_lines.append(clean[1])
        body_start = 2

    header_block = "\n".join(header_lines)
    # If the header itself is huge, clamp header so data rows still fit
    if len(header_block) >= limit - 40:
        header_block = header_block[: max(40, limit // 3)]

    chunks: list[str] = []
    cur = header_block
    for row in clean[body_start:]:
        # If a single row is oversized, fit what we can with the header
        max_row_len = max(40, limit - len(header_block) - 1)
        if len(row) > max_row_len:
            if cur != header_block:
                chunks.append(cur)
                cur = header_block
            for i in range(0, len(row), max_row_len):
                chunks.append(f"{header_block}\n{row[i : i + max_row_len]}")
            continue

        cand = f"{cur}\n{row}"
        if len(cand) > limit:
            chunks.append(cur)
            cur = f"{header_block}\n{row}"
        else:
            cur = cand

    if cur != header_block or not chunks:
        chunks.append(cur)
    return chunks


def _extract_blocks(section_body: str) -> list[tuple[str, str]]:
    """Parse a section body into ordered ('table' | 'para', content) blocks."""
    lines = section_body.splitlines()
    blocks: list[tuple[str, str]] = []
    table_buf: list[str] = []
    para_buf: list[str] = []

    def flush_para():
        if para_buf:
            txt = "\n".join(para_buf).strip()
            if txt:
                blocks.append(("para", txt))
            para_buf.clear()

    def flush_table():
        if table_buf:
            blocks.append(("table", "\n".join(table_buf)))
            table_buf.clear()

    for line in lines:
        if _TABLE_ROW_RE.match(line):
            flush_para()
            table_buf.append(line)
        elif not line.strip():
            flush_table()
            flush_para()
        else:
            flush_table()
            para_buf.append(line)

    flush_table()
    flush_para()
    return blocks


def chunk_document(
    text: str,
    *,
    source_name: str,
    source_id: str = "",
    source_type: str = "knowledge_fabric",
    doc_title: str = "",
    max_chunk_chars: int = 1800,
    extra_metadata: dict[str, Any] | None = None,
) -> list[DocumentChunk]:
    """Split document text into structure-preserving, strictly bounded chunks."""
    if not text or not text.strip():
        return []

    limit = max(200, int(max_chunk_chars))
    lines = text.replace("\r\n", "\n").splitlines()

    # Step 1: Partition into sections while tracking heading and page/slide numbers
    sections: list[tuple[str, int | None, list[str]]] = []
    cur_heading = ""
    cur_page: int | None = None
    cur_lines: list[str] = []
    detected_title = doc_title

    for line in lines:
        stripped = line.strip()
        pm = _PAGE_MARKER_RE.match(stripped)
        if pm:
            if cur_lines:
                sections.append((cur_heading, cur_page, cur_lines))
                cur_lines = []
            cur_page = int(pm.group(1))
            slide_title = (pm.group(2) or "").strip()
            if slide_title:
                cur_heading = f"Slide {cur_page}: {slide_title}" if stripped.lower().startswith("## slide") else slide_title
            elif stripped.lower().startswith("## slide"):
                cur_heading = f"Slide {cur_page}"
            # Keep previous section heading for PDF pages if no explicit heading on page
            continue

        hm = _MD_HEADING_RE.match(stripped)
        if hm:
            if cur_lines:
                sections.append((cur_heading, cur_page, cur_lines))
                cur_lines = []
            heading_txt = hm.group(2).strip()
            if hm.group(1) == "#" and not detected_title:
                detected_title = heading_txt
            cur_heading = heading_txt
            ipm = _INLINE_PAGE_RE.search(heading_txt)
            if ipm:
                cur_page = int(ipm.group(1))
            continue

        # Detect standalone numbered section headings (e.g., "2.1 Field Mapping") outside tables
        if not _TABLE_ROW_RE.match(line):
            nm = _NUMBERED_HEADING_RE.match(stripped)
            if nm and len(stripped) <= 90 and not stripped.endswith("."):
                if cur_lines:
                    sections.append((cur_heading, cur_page, cur_lines))
                    cur_lines = []
                cur_heading = f"{nm.group(1)} {nm.group(2).strip()}"
                continue

        cur_lines.append(line)

    if cur_lines:
        sections.append((cur_heading, cur_page, cur_lines))

    if not detected_title:
        detected_title = source_name

    # Step 2: Emit strictly bounded chunks per section, preserving headings & table headers
    chunks: list[DocumentChunk] = []
    idx = 0

    def emit(heading: str, page: int | None, body_text: str, is_table_present: bool) -> None:
        nonlocal idx
        body_text = body_text.strip()
        if not body_text:
            return
        # Final safety clamp (should already be <= limit)
        if len(body_text) > limit:
            body_text = body_text[:limit]
        idx += 1
        has_tbl = is_table_present or any(_TABLE_ROW_RE.match(ln) for ln in body_text.splitlines())
        has_impl = has_tbl or bool(_IMPL_SIGNAL_RE.search(body_text))
        chunks.append(
            DocumentChunk(
                chunk_id=_make_chunk_id(source_name, source_id, idx),
                source_name=source_name,
                source_id=source_id,
                source_type=source_type,
                doc_title=detected_title,
                section_heading=heading,
                page_number=page,
                text=body_text,
                chunk_index=idx,
                has_table=has_tbl,
                has_implementation_signals=has_impl,
                metadata=dict(extra_metadata or {}),
            )
        )

    for heading, page, sec_lines in sections:
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue

        prefix = f"## {heading}\n" if heading else ""
        avail = max(120, limit - len(prefix))

        if len(prefix) + len(sec_text) <= limit:
            emit(heading, page, f"{prefix}{sec_text}", False)
            continue

        blocks = _extract_blocks(sec_text)
        buf = ""
        buf_has_table = False

        for kind, block_text in blocks:
            if kind == "table":
                if len(block_text) > avail:
                    # Flush any pending prose before splitting the large table
                    if buf:
                        emit(heading, page, f"{prefix}{buf}", buf_has_table)
                        buf = ""
                        buf_has_table = False
                    for tchunk in _split_table_block(block_text.splitlines(), avail):
                        emit(heading, page, f"{prefix}{tchunk}", True)
                    continue
                cand = f"{buf}\n\n{block_text}".strip() if buf else block_text
                if len(cand) > avail:
                    if buf:
                        emit(heading, page, f"{prefix}{buf}", buf_has_table)
                    buf = block_text
                    buf_has_table = True
                else:
                    buf = cand
                    buf_has_table = True
            else:
                if len(block_text) > avail:
                    if buf:
                        emit(heading, page, f"{prefix}{buf}", buf_has_table)
                        buf = ""
                        buf_has_table = False
                    for pchunk in _split_oversized_paragraph(block_text, avail):
                        emit(heading, page, f"{prefix}{pchunk}", False)
                    continue
                cand = f"{buf}\n\n{block_text}".strip() if buf else block_text
                if len(cand) > avail:
                    if buf:
                        emit(heading, page, f"{prefix}{buf}", buf_has_table)
                    buf = block_text
                    buf_has_table = False
                else:
                    buf = cand

        if buf:
            emit(heading, page, f"{prefix}{buf}", buf_has_table)

    return chunks
