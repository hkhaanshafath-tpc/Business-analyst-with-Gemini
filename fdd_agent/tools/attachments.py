"""Relevance-aware ServiceNow attachment extraction, chunking, prioritization, and budgeting.

Replaces arbitrary first-N-character truncation and API-order budget exhaustion:
  1. Downloads and extracts documents completely (bounded only by an explicit safety ceiling).
  2. Captures rich extraction metadata and failure/partial/skip/exclusion taxonomy per file.
  3. Divides extracted text into structure-preserving chunks (headings, pages, table headers).
  4. Prioritizes attachments and chunks by relevance to the specific Request Item.
  5. Enforces `ATTACHMENT_MAX_TOTAL_CHARS` strictly without ever exceeding remaining budget.
"""

from dataclasses import dataclass, field
import logging
import math
import re
from typing import Any, Callable

from .. import config
from .chunking import DocumentChunk, chunk_document
from .extract import ExtractionResult, extract_document
from .observability import log_stage_metrics

logger = logging.getLogger(__name__)

_STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "by", "from", "be", "have",
    "has", "had", "do", "does", "did", "need", "please", "task", "number", "sctask",
    "ritm", "req", "request", "item", "change", "new", "will", "should", "must",
}

_DOC_INTENT_KEYWORDS = {
    "fdd", "fs", "spec", "specification", "functional", "technical", "design",
    "mapping", "config", "configuration", "kdd", "sop", "process", "workflow",
    "integration", "interface", "report", "requirement", "requirements", "matrix",
    "uat", "test", "rules", "architecture", "setup", "baseline", "guide", "data",
}

_LOW_VALUE_FILENAME_RE = re.compile(
    r"(logo|signature|banner|icon|favicon|outlook|image00\d|clip_image)",
    re.IGNORECASE,
)

# Technical codes/acronyms: e.g. OTC_RPT_029, KDD, IMCC, GCM, u_approval_level, API_V2
_TECH_ID_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Z0-9_-]*|[a-z]+_[a-z0-9_]+|[A-Z]{2,}\d+)\b")


def _tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower())
    return [w for w in words if w not in _STOPWORDS]


def _extract_tech_ids(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TECH_ID_RE.finditer(text or "") if len(m.group(0)) >= 2}


def build_ticket_query_text(
    task: dict | None = None,
    requested_item: dict | None = None,
    ritm_variables: list[dict] | None = None,
    journal: list[dict] | None = None,
) -> str:
    """Assemble full Request Item text for attachment relevance scoring (no 300-char cutoff)."""
    parts: list[str] = []
    if task:
        for k in ("short_description", "description", "business_service", "cmdb_ci", "u_project"):
            v = task.get(k)
            if v:
                parts.append(str(v))
    if requested_item:
        for k in ("short_description", "description", "cat_item"):
            v = requested_item.get(k)
            if v:
                parts.append(str(v))
    for v in ritm_variables or []:
        q = v.get("question") or ""
        a = v.get("answer") or ""
        if q or a:
            parts.append(f"{q}: {a}")
    for j in (journal or [])[-15:]:
        txt = (j.get("text") or "").strip()
        if txt:
            parts.append(txt[:1000])
    return "\n".join(parts)


@dataclass
class ProcessedAttachment:
    file_name: str
    attachment_id: str
    attached_to: str
    content_type: str
    size_bytes: int
    extracted_chars: int = 0
    extracted_pages: int | None = None
    # Taxonomy: extracted | partial | empty | failed | unsupported | skipped_size | excluded_relevance | excluded_budget
    extraction_status: str = "extracted"
    raw_status: str = "ok"
    extraction_error: str | None = None
    is_partial: bool = False
    is_truncated: bool = False
    retained_chars: int = 0
    total_chunks: int = 0
    retained_chunks: int = 0
    relevance_score: float = 0.0
    excluded: bool = False
    exclusion_reason: str | None = None
    warnings: list[str] = field(default_factory=list)
    full_text: str = ""
    retained_text: str = ""
    chunks: list[DocumentChunk] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_name": self.file_name,
            "attachment_id": self.attachment_id,
            "attached_to": self.attached_to,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
            "extracted_chars": self.extracted_chars,
            "extracted_pages": self.extracted_pages,
            "extraction_status": self.extraction_status,
            "status": self.raw_status,
            "extraction_error": self.extraction_error,
            "is_partial": self.is_partial,
            "is_truncated": self.is_truncated,
            "retained_chars": self.retained_chars,
            "total_chunks": self.total_chunks,
            "retained_chunks": self.retained_chunks,
            "relevance_score": round(self.relevance_score, 3),
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
            "warnings": list(self.warnings),
            "text": self.retained_text,
        }


@dataclass
class AttachmentProcessingResult:
    attachments: list[dict[str, Any]]
    selected_chunks: list[dict[str, Any]]
    warnings: list[str]
    summary: dict[str, Any]


def _score_attachment(att: ProcessedAttachment, q_tokens: set[str], q_tech_ids: set[str]) -> float:
    """Prioritize attachments by relevance to the Request Item, independent of return order."""
    if not att.full_text.strip():
        return 0.0

    name_tokens = set(_tokenize(att.file_name))
    name_overlap = len(name_tokens & q_tokens)
    name_tech_overlap = len(_extract_tech_ids(att.file_name) & q_tech_ids)
    intent_hits = len(name_tokens & _DOC_INTENT_KEYWORDS)

    # Sample content across ALL chunks (not just the first few KB!) so end-of-doc matches count.
    content_tokens: set[str] = set()
    content_tech_ids: set[str] = set()
    table_chunks = 0
    impl_chunks = 0
    for ch in att.chunks:
        content_tokens.update(_tokenize(ch.text))
        content_tech_ids.update(_extract_tech_ids(ch.text))
        if ch.has_table:
            table_chunks += 1
        if ch.has_implementation_signals:
            impl_chunks += 1

    content_overlap = len(content_tokens & q_tokens)
    tech_overlap = len(content_tech_ids & q_tech_ids)
    overlap_ratio = content_overlap / max(1, len(q_tokens)) if q_tokens else 0.0

    score = (
        name_overlap * 3.0
        + name_tech_overlap * 5.0
        + intent_hits * 1.2
        + content_overlap * 0.6
        + overlap_ratio * 8.0
        + tech_overlap * 4.0
        + min(table_chunks, 5) * 0.8
        + min(impl_chunks, 5) * 0.4
    )

    if _LOW_VALUE_FILENAME_RE.search(att.file_name):
        score *= 0.2

    # Ensure every valid extracted document has a small non-zero baseline if query is empty
    if not q_tokens and att.extracted_chars > 0:
        score = max(score, 1.0 + intent_hits * 0.5)

    return round(score, 4)


def _score_chunks(
    attachments: list[ProcessedAttachment],
    q_tokens: list[str],
    q_tech_ids: set[str],
) -> dict[str, float]:
    """BM25-inspired scoring across all attachment chunks."""
    all_chunks: list[tuple[ProcessedAttachment, DocumentChunk]] = [
        (att, ch) for att in attachments for ch in att.chunks
    ]
    if not all_chunks:
        return {}

    q_set = set(q_tokens)
    n = len(all_chunks)
    df: dict[str, int] = {}
    tokenized: dict[str, list[str]] = {}
    head_tokenized: dict[str, set[str]] = {}

    for att, ch in all_chunks:
        toks = _tokenize(ch.text)
        htoks = set(_tokenize(f"{att.file_name} {ch.section_heading}"))
        tokenized[ch.chunk_id] = toks
        head_tokenized[ch.chunk_id] = htoks
        for t in set(toks) | htoks:
            df[t] = df.get(t, 0) + 1

    avg_len = sum(len(v) for v in tokenized.values()) / max(1, n)
    k1, b = 1.2, 0.75
    scores: dict[str, float] = {}

    for att, ch in all_chunks:
        toks = tokenized[ch.chunk_id]
        htoks = head_tokenized[ch.chunk_id]
        counts: dict[str, int] = {}
        for t in toks:
            counts[t] = counts.get(t, 0) + 1
        dl = len(toks) or 1

        s = 0.0
        for t in q_set:
            idf = math.log(1.0 + (n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5))
            tf = counts.get(t, 0)
            if tf:
                s += idf * ((tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, avg_len))))
            if t in htoks:
                s += idf * 1.8

        # Boost exact technical acronyms/IDs & implementation density
        ch_tech = _extract_tech_ids(ch.text)
        tech_hits = len(ch_tech & q_tech_ids)
        if tech_hits:
            s += tech_hits * 3.0
        if ch.has_table:
            s += 1.2
        if ch.has_implementation_signals:
            s += 0.6

        # Mild boost from parent attachment relevance so core specs win ties
        s += min(att.relevance_score, 30.0) * 0.08
        if not q_set:
            # Preserve document order when no ticket query terms exist
            s += max(0.1, 2.0 - ch.chunk_index * 0.01)

        scores[ch.chunk_id] = round(s, 4)

    return scores


def _format_chunk_block(ch: DocumentChunk) -> str:
    loc_parts = [f"Chunk: {ch.chunk_id}"]
    if ch.page_number is not None:
        loc_parts.append(f"Page {ch.page_number}")
    if ch.section_heading:
        loc_parts.append(f"Section: {ch.section_heading}")
    header = f"[ATTACHMENT_EVIDENCE | {ch.source_name} | {' | '.join(loc_parts)}]"
    return f"{header}\n{ch.text}"


def process_attachments(
    raw_items: list[dict[str, Any]],
    download_fn: Callable[[str], bytes],
    *,
    ticket_query_text: str = "",
    max_bytes: int | None = None,
    max_extracted_chars: int | None = None,
    max_total_chars: int | None = None,
    chunk_size: int | None = None,
    task_number: str = "",
) -> AttachmentProcessingResult:
    """Download, extract completely, prioritize, chunk, and strictly budget attachments.

    `raw_items` items contain: `sys_id` (or `attachment_id`), `file_name`, `attached_to`,
    `content_type`, `size_bytes`.
    """
    max_bytes = config.ATTACHMENT_MAX_BYTES if max_bytes is None else max_bytes
    max_extracted_chars = (
        config.ATTACHMENT_MAX_EXTRACTED_CHARS if max_extracted_chars is None else max_extracted_chars
    )
    max_total_chars = config.ATTACHMENT_MAX_TOTAL_CHARS if max_total_chars is None else max_total_chars
    chunk_size = config.ATTACHMENT_CHUNK_SIZE if chunk_size is None else chunk_size

    processed: list[ProcessedAttachment] = []
    downloaded_count = 0

    # ---- Step 1: Download & extract completely (no arbitrary 40k slice) ----
    for meta in raw_items:
        att_id = str(meta.get("sys_id") or meta.get("attachment_id") or "")
        name = str(meta.get("file_name") or "unnamed")
        attached_to = str(meta.get("attached_to") or task_number or "")
        ctype = str(meta.get("content_type") or "")
        size = int(meta.get("size_bytes") or 0)

        pa = ProcessedAttachment(
            file_name=name,
            attachment_id=att_id,
            attached_to=attached_to,
            content_type=ctype,
            size_bytes=size,
        )

        if size > max_bytes:
            pa.extraction_status = "skipped_size"
            pa.raw_status = "skipped: too large"
            pa.excluded = True
            pa.exclusion_reason = f"skipped_size: {size} bytes exceeds limit ({max_bytes} bytes)"
            pa.warnings.append(pa.exclusion_reason)
            processed.append(pa)
            continue

        try:
            data = download_fn(att_id)
            downloaded_count += 1
        except Exception as exc:  # noqa: BLE001
            pa.extraction_status = "failed"
            pa.raw_status = f"error: {exc}"
            pa.extraction_error = str(exc)
            pa.excluded = True
            pa.exclusion_reason = f"download_failed: {exc}"
            pa.warnings.append(pa.exclusion_reason)
            processed.append(pa)
            continue

        # Update size if ServiceNow metadata omitted size_bytes
        if not pa.size_bytes and data:
            pa.size_bytes = len(data)

        ext: ExtractionResult = extract_document(
            name,
            ctype,
            data,
            max_extracted_chars=max_extracted_chars,
        )
        pa.extracted_chars = ext.extracted_chars
        pa.extracted_pages = ext.extracted_pages
        pa.extraction_status = ext.status
        pa.raw_status = ext.raw_status
        pa.extraction_error = ext.error
        pa.is_partial = ext.is_partial
        pa.is_truncated = ext.is_truncated
        pa.warnings.extend(ext.warnings)
        pa.full_text = ext.text

        if ext.status in ("unsupported", "failed", "empty"):
            pa.excluded = True
            pa.exclusion_reason = ext.status
        else:
            pa.chunks = chunk_document(
                ext.text,
                source_name=name,
                source_id=att_id,
                source_type="servicenow_attachment",
                max_chunk_chars=chunk_size,
                extra_metadata={"attached_to": attached_to, "content_type": ctype},
            )
            pa.total_chunks = len(pa.chunks)

        processed.append(pa)

    # ---- Step 2: Score & prioritize attachments by relevance to the Request Item ----
    q_tokens_list = _tokenize(ticket_query_text)
    q_tokens = set(q_tokens_list)
    q_tech_ids = _extract_tech_ids(ticket_query_text)

    eligible = [pa for pa in processed if pa.chunks]
    for pa in eligible:
        pa.relevance_score = _score_attachment(pa, q_tokens, q_tech_ids)

    # Sort eligible attachments highest-relevance first (stable tie-breaker by filename)
    eligible.sort(key=lambda a: (-a.relevance_score, a.file_name.lower()))
    chunk_scores = _score_chunks(eligible, q_tokens_list, q_tech_ids)

    # ---- Step 3: Strict total budget selection (relevance-first, NEVER exceeding budget) ----
    remaining = max(0, int(max_total_chars))
    selected_by_att: dict[str, list[DocumentChunk]] = {pa.attachment_id or pa.file_name: [] for pa in eligible}

    def _att_key(pa: ProcessedAttachment) -> str:
        return pa.attachment_id or pa.file_name

    total_formatted_needed = sum(
        len(_format_chunk_block(ch)) + 2 for pa in eligible for ch in pa.chunks
    )

    if total_formatted_needed <= remaining:
        # Everything fits comfortably inside budget -> keep 100% of every eligible attachment!
        for pa in eligible:
            selected_by_att[_att_key(pa)] = list(pa.chunks)
            remaining -= sum(len(_format_chunk_block(ch)) + 2 for ch in pa.chunks)
    else:
        # Budget-constrained selection:
        # Phase A: Guarantee top-ranked chunk(s) from each relevant attachment in priority order
        # so high-value secondary docs are not starved by one massive attachment.
        selected_ids: set[str] = set()
        for pa in eligible:
            if remaining <= 0:
                break
            ranked_local = sorted(pa.chunks, key=lambda c: (-chunk_scores.get(c.chunk_id, 0.0), c.chunk_index))
            # Allow up to 2 seed chunks per prioritized attachment in pass A
            seeded = 0
            for ch in ranked_local:
                if seeded >= 2:
                    break
                block_len = len(_format_chunk_block(ch)) + 2
                if block_len <= remaining:
                    selected_by_att[_att_key(pa)].append(ch)
                    selected_ids.add(ch.chunk_id)
                    remaining -= block_len
                    seeded += 1
                elif not selected_ids and remaining > 80:
                    # Extreme case: tiny total budget smaller than even one chunk -> explicit clamp
                    clamped_len = max(20, remaining - 140)
                    clamped_chunk = DocumentChunk(
                        chunk_id=ch.chunk_id,
                        source_name=ch.source_name,
                        source_id=ch.source_id,
                        source_type=ch.source_type,
                        doc_title=ch.doc_title,
                        section_heading=ch.section_heading,
                        page_number=ch.page_number,
                        text=ch.text[:clamped_len],
                        chunk_index=ch.chunk_index,
                        has_table=ch.has_table,
                        has_implementation_signals=ch.has_implementation_signals,
                        metadata={**ch.metadata, "clamped_to_budget": True},
                    )
                    selected_by_att[_att_key(pa)].append(clamped_chunk)
                    selected_ids.add(ch.chunk_id)
                    pa.is_truncated = True
                    remaining = 0
                    break

        # Phase B: Fill remaining budget globally with the highest-scoring unselected chunks
        pool: list[tuple[float, ProcessedAttachment, DocumentChunk]] = []
        for pa in eligible:
            for ch in pa.chunks:
                if ch.chunk_id not in selected_ids:
                    pool.append((chunk_scores.get(ch.chunk_id, 0.0), pa, ch))
        pool.sort(key=lambda item: (-item[0], -item[1].relevance_score, item[2].chunk_index))

        for _, pa, ch in pool:
            if remaining <= 0:
                break
            block_len = len(_format_chunk_block(ch)) + 2
            if block_len <= remaining:
                selected_by_att[_att_key(pa)].append(ch)
                selected_ids.add(ch.chunk_id)
                remaining -= block_len

    # ---- Step 4: Finalize retained text, strict budget verification, and observability ----
    selected_chunks_out: list[dict[str, Any]] = []
    all_warnings: list[str] = []
    running_retained_total = 0

    for pa in processed:
        if pa.chunks:
            chosen = selected_by_att.get(_att_key(pa), [])
            chosen.sort(key=lambda c: c.chunk_index)

            # Hard safety guard ensuring total retained characters NEVER exceed max_total_chars
            final_chosen: list[DocumentChunk] = []
            parts: list[str] = []
            for ch in chosen:
                blk = _format_chunk_block(ch)
                sep_len = 2 if parts else 0
                if running_retained_total + len(blk) + sep_len > max_total_chars:
                    avail = max_total_chars - running_retained_total - sep_len
                    if avail > 60 and not final_chosen and not selected_chunks_out:
                        blk = blk[:avail]
                        parts.append(blk)
                        running_retained_total += len(blk) + sep_len
                        final_chosen.append(ch)
                        pa.is_truncated = True
                    break
                parts.append(blk)
                running_retained_total += len(blk) + sep_len
                final_chosen.append(ch)

            pa.retained_text = "\n\n".join(parts)
            pa.retained_chars = len(pa.retained_text)
            pa.retained_chunks = len(final_chosen)

            if pa.retained_chunks == 0:
                pa.excluded = True
                if pa.relevance_score <= 0.0 and q_tokens:
                    pa.extraction_status = "excluded_relevance"
                    pa.exclusion_reason = "excluded_relevance: no overlap with Request Item"
                else:
                    pa.extraction_status = "excluded_budget"
                    pa.exclusion_reason = f"excluded_budget: total attachment budget ({max_total_chars} chars) exhausted"
                pa.raw_status = pa.exclusion_reason
                pa.warnings.append(pa.exclusion_reason)
            elif pa.retained_chunks < pa.total_chunks:
                pa.is_truncated = True
                pa.is_partial = True
                if pa.extraction_status == "extracted":
                    pa.extraction_status = "partial"
                pa.warnings.append(
                    f"Retained {pa.retained_chunks}/{pa.total_chunks} most relevant chunks "
                    f"({pa.retained_chars}/{pa.extracted_chars} chars) within total attachment budget."
                )

            for ch in final_chosen:
                selected_chunks_out.append({
                    "chunk_id": ch.chunk_id,
                    "source_name": ch.source_name,
                    "source_id": ch.source_id,
                    "source_type": ch.source_type,
                    "attached_to": pa.attached_to,
                    "page_number": ch.page_number,
                    "section_heading": ch.section_heading,
                    "source_tag": ch.source_tag,
                    "score": chunk_scores.get(ch.chunk_id, 0.0),
                    "has_table": ch.has_table,
                    "has_implementation_signals": ch.has_implementation_signals,
                    "char_count": ch.char_count,
                    "text": ch.text,
                })

        for w in pa.warnings:
            all_warnings.append(f"[{pa.file_name}] {w}")

        # Per-attachment structured telemetry (metadata only; no raw text)
        log_stage_metrics(
            logger,
            "AttachmentProcessing",
            {
                "task_number": task_number,
                "attachment_name": pa.file_name,
                "attachment_id": pa.attachment_id,
                "size_bytes": pa.size_bytes,
                "extracted_chars": pa.extracted_chars,
                "extracted_pages": pa.extracted_pages,
                "retained_chars": pa.retained_chars,
                "retained_chunks": pa.retained_chunks,
                "total_chunks": pa.total_chunks,
                "extraction_status": pa.extraction_status,
                "is_partial": pa.is_partial,
                "is_truncated": pa.is_truncated,
                "excluded": pa.excluded,
                "exclusion_reason": pa.exclusion_reason,
                "relevance_score": pa.relevance_score,
            },
        )

    # Order output attachments by relevance (prioritized first), then excluded/skipped
    processed.sort(key=lambda a: (a.excluded, -a.relevance_score, a.file_name.lower()))

    status_counts: dict[str, int] = {}
    for pa in processed:
        status_counts[pa.extraction_status] = status_counts.get(pa.extraction_status, 0) + 1

    summary = {
        "discovered": len(raw_items),
        "downloaded": downloaded_count,
        "extracted_full": status_counts.get("extracted", 0),
        "extracted_partial": status_counts.get("partial", 0),
        "empty": status_counts.get("empty", 0),
        "skipped_size": status_counts.get("skipped_size", 0),
        "unsupported": status_counts.get("unsupported", 0),
        "failed": status_counts.get("failed", 0),
        "excluded_budget": status_counts.get("excluded_budget", 0),
        "excluded_relevance": status_counts.get("excluded_relevance", 0),
        "total_extracted_chars": sum(pa.extracted_chars for pa in processed),
        "total_retained_chars": sum(pa.retained_chars for pa in processed),
        "budget_limit_chars": max_total_chars,
        "selected_chunk_count": len(selected_chunks_out),
    }

    return AttachmentProcessingResult(
        attachments=[pa.to_dict() for pa in processed],
        selected_chunks=selected_chunks_out,
        warnings=all_warnings,
        summary=summary,
    )
