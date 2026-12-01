"""Evidence-first context assembly and priority-budgeted handoff from Context Agent to Drafter/Reviewer.

Responsibilities:
  1. `build_servicenow_context_pack`: Converts raw ServiceNow JSON into a clean, non-duplicated
     input pack for `context_agent` (full task/RITM/variables, journal, attachment inventory
     metadata, prioritized attachment chunks, links, and extraction/retrieval warnings).
  2. `build_drafter_handoff`: Parses the Context Agent's structured output (sections A..M) and
     combines it with deterministic source evidence chunks (attachments + Knowledge Fabric)
     under a strict priority-based character budget—never truncating blindly from the end.
"""

import json
import logging
import re
from typing import Any

from .. import config
from .observability import estimate_tokens

logger = logging.getLogger(__name__)

# Matches section headers like "A. REQUEST OVERVIEW", "### M. EVIDENCE PACK", "M. Evidence Pack:"
_SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?([A-M])\.\s+([^\n:]+?)\s*:?\s*$",
    re.MULTILINE,
)

_REQ_ID_RE = re.compile(r"\bFR-\d+\b", re.IGNORECASE)
_EV_ID_RE = re.compile(r"\bEV-[A-Z0-9-]+\b", re.IGNORECASE)
_OQ_ID_RE = re.compile(r"\b(?:OQ|Q)-\d+\b", re.IGNORECASE)


def _safe_load_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"raw": parsed}
        except Exception:  # noqa: BLE001
            return {"raw_text": raw}
    return {}


def build_servicenow_context_pack(
    snow_raw_data: Any,
    retrieval_warnings: list[str] | None = None,
    *,
    max_chars: int | None = None,
) -> tuple[str, list[str]]:
    """Build a non-duplicated, priority-ordered ServiceNow pack for Context Agent.

    Returns `(formatted_pack, aggregated_warnings)`.
    """
    budget = max_chars or config.CONTEXT_SERVICENOW_MAX_CHARS
    data = _safe_load_json(snow_raw_data)
    if not data:
        return "No ServiceNow data available.", list(retrieval_warnings or [])

    if data.get("status") == "error":
        err = data.get("error_message") or "ServiceNow retrieval error."
        return f"SERVICENOW_ERROR: {err}", [err, *(retrieval_warnings or [])]

    if "raw_text" in data and not data.get("task"):
        return str(data["raw_text"])[:budget], list(retrieval_warnings or [])

    task = data.get("task") or {}
    ritm = data.get("requested_item") or {}
    variables = data.get("ritm_variables") or []
    journal = data.get("journal") or []
    attachments = data.get("attachments") or []
    attachment_chunks = data.get("attachment_chunks") or []
    links = data.get("links") or []
    ext_warnings = list(data.get("extraction_warnings") or [])
    all_warnings = ext_warnings + list(retrieval_warnings or [])

    sections: list[tuple[int, str, str]] = []  # (priority, title, body)

    # Priority 1: Core Task & Parent RITM (never truncated)
    core_lines = ["=== SERVICENOW TASK ==="]
    for k in (
        "number", "short_description", "description", "state", "priority",
        "assignment_group", "assigned_to", "opened_by", "due_date",
        "request_item", "request", "cmdb_ci", "business_service", "u_project", "close_notes",
    ):
        v = task.get(k)
        if v not in (None, ""):
            core_lines.append(f"{k}: {v}")
    if ritm:
        core_lines.append("\n=== PARENT REQUESTED ITEM (RITM) ===")
        for k in ("number", "short_description", "description", "cat_item", "requested_for", "opened_by", "stage", "request"):
            v = ritm.get(k)
            if v not in (None, ""):
                core_lines.append(f"{k}: {v}")
    sections.append((1, "core", "\n".join(core_lines)))

    # Priority 2: RITM Catalog Variables
    if variables:
        vlines = ["=== RITM CATALOG VARIABLES ==="]
        for v in variables:
            vlines.append(f"- {v.get('question', '')}: {v.get('answer', '')}")
        sections.append((2, "variables", "\n".join(vlines)))

    # Priority 3: Attachment Inventory Metadata (compact table, always included)
    if attachments:
        mlines = ["=== ATTACHMENT INVENTORY & EXTRACTION METADATA ==="]
        for a in attachments:
            status = a.get("extraction_status") or a.get("status") or "unknown"
            pages = a.get("extracted_pages")
            page_str = f", pages={pages}" if pages is not None else ""
            excl = f", exclusion={a['exclusion_reason']}" if a.get("exclusion_reason") else ""
            trunc = ", truncated=YES" if a.get("is_truncated") else ""
            partial = ", partial=YES" if a.get("is_partial") else ""
            mlines.append(
                f"- {a.get('file_name')} (id={a.get('attachment_id') or '-'}, attached_to={a.get('attached_to') or '-'}, "
                f"type={a.get('content_type') or '-'}, size={a.get('size_bytes', 0)}B, status={status}{page_str}, "
                f"extracted={a.get('extracted_chars', len(a.get('text') or ''))}c, "
                f"retained={a.get('retained_chars', len(a.get('text') or ''))}c, "
                f"relevance={a.get('relevance_score', 0)}{partial}{trunc}{excl})"
            )
        sections.append((3, "att_meta", "\n".join(mlines)))

    # Priority 4: Extraction & Retrieval Warnings + Links
    if all_warnings or links:
        wlines: list[str] = []
        if links:
            wlines.append("=== LINKS MENTIONED IN TICKET ===")
            for ln in links:
                wlines.append(f"- [{ln.get('kind', 'other')}] {ln.get('url')}")
        if all_warnings:
            wlines.append("=== EXTRACTION & RETRIEVAL WARNINGS ===")
            for w in all_warnings[:25]:
                wlines.append(f"- {w}")
        sections.append((4, "warnings_links", "\n".join(wlines)))

    # Priority 5: Relevant Journal Entries (comments & work notes)
    if journal:
        jlines = ["=== JOURNAL (COMMENTS & WORK NOTES) ==="]
        seen_j: set[str] = set()
        for j in journal:
            txt = (j.get("text") or "").strip()
            if not txt or txt in seen_j:
                continue
            seen_j.add(txt)
            jlines.append(
                f"[{j.get('at') or ''} | {j.get('type') or 'note'} | by {j.get('by') or 'unknown'}]\n{txt}"
            )
        sections.append((5, "journal", "\n".join(jlines)))

    # Assemble fixed sections first, then allocate remaining budget to prioritized attachment chunks
    out_parts: list[str] = []
    used = 0
    for _, _, body in sorted(sections, key=lambda x: x[0]):
        if used + len(body) + 2 <= budget or not out_parts:
            out_parts.append(body)
            used += len(body) + 2
        else:
            avail = budget - used - 2
            if avail > 200:
                out_parts.append(body[:avail] + "\n...[trimmed to context budget]")
                used = budget

    # Priority 6: Retained Attachment Content (prefer structured chunks by score, no duplicate text)
    remaining = max(0, budget - used)
    if remaining > 200:
        att_blocks: list[str] = []
        if attachment_chunks:
            # Sort chunks by score desc for selection, then group by source & original order
            ranked = sorted(
                enumerate(attachment_chunks),
                key=lambda iv: (-float(iv[1].get("score", 0.0)), iv[0]),
            )
            chosen_idx: list[int] = []
            att_used = 0
            header_reserve = 60
            for idx, ch in ranked:
                loc = f"Chunk:{ch.get('chunk_id', '')}"
                if ch.get("page_number") is not None:
                    loc += f" | Page {ch['page_number']}"
                if ch.get("section_heading"):
                    loc += f" | {ch['section_heading']}"
                blk = f"[SOURCE: {ch.get('source_name', 'attachment')} > {loc}]\n{ch.get('text', '')}"
                if att_used + len(blk) + 2 + header_reserve <= remaining:
                    chosen_idx.append(idx)
                    att_used += len(blk) + 2
            chosen_idx.sort()
            for idx in chosen_idx:
                ch = attachment_chunks[idx]
                loc = f"Chunk:{ch.get('chunk_id', '')}"
                if ch.get("page_number") is not None:
                    loc += f" | Page {ch['page_number']}"
                if ch.get("section_heading"):
                    loc += f" | {ch['section_heading']}"
                att_blocks.append(f"[SOURCE: {ch.get('source_name', 'attachment')} > {loc}]\n{ch.get('text', '')}")
            if len(chosen_idx) < len(attachment_chunks):
                all_warnings.append(
                    f"Context Agent ServiceNow budget ({budget} chars) included "
                    f"{len(chosen_idx)}/{len(attachment_chunks)} attachment chunks."
                )
        else:
            # Backward-compatible path when attachment_chunks is absent (legacy mock payloads)
            att_used = 0
            for a in attachments:
                txt = (a.get("text") or "").strip()
                if not txt:
                    continue
                blk = f"[ATTACHMENT: {a.get('file_name', 'unnamed')}]\n{txt}"
                if att_used + len(blk) + 2 <= remaining - 60:
                    att_blocks.append(blk)
                    att_used += len(blk) + 2
                else:
                    avail = remaining - 60 - att_used
                    if avail > 200:
                        att_blocks.append(blk[:avail] + "\n...[trimmed to context budget]")
                        att_used = remaining - 60
                    break

        if att_blocks:
            out_parts.append("=== SERVICENOW ATTACHMENT EVIDENCE ===\n" + "\n\n".join(att_blocks))

    return "\n\n".join(out_parts), all_warnings


def parse_context_sections(context_text: str) -> dict[str, str]:
    """Extract lettered sections A..M from the Context Agent output."""
    text = (context_text or "").strip()
    if not text:
        return {}
    matches = list(_SECTION_HEADER_RE.finditer(text))
    if not matches:
        return {"FULL": text}

    parsed: dict[str, str] = {}
    for i, m in enumerate(matches):
        letter = m.group(1).upper()
        title = m.group(2).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        # Strip trailing CONTEXT_STATUS line from the last section
        body = re.sub(r"\n*CONTEXT_STATUS:.*$", "", body, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed[letter] = f"### {letter}. {title}\n{body}" if body else ""
    return parsed


def _build_deterministic_evidence_items(
    snow_raw_data: Any,
    kb_meta: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Assemble deterministic, source-grounded evidence items from attachments & Knowledge Fabric."""
    data = _safe_load_json(snow_raw_data)
    items: list[dict[str, Any]] = []
    source_refs: dict[str, dict[str, str]] = {}

    # 1. ServiceNow attachment chunks (prioritized)
    att_chunks = data.get("attachment_chunks") or []
    for idx, ch in enumerate(att_chunks, 1):
        ev_id = f"EV-ATT-{idx:02d}"
        src_name = ch.get("source_name") or "attachment"
        page = ch.get("page_number")
        sec = ch.get("section_heading") or (f"Page {page}" if page is not None else "Document")
        items.append({
            "evidence_id": ev_id,
            "evidence_type": "servicenow_attachment_table" if ch.get("has_table") else "servicenow_attachment",
            "source_document": src_name,
            "page": page,
            "section": sec,
            "chunk_id": ch.get("chunk_id") or "",
            "score": float(ch.get("score") or 0.0),
            "has_table": bool(ch.get("has_table")),
            "has_impl": bool(ch.get("has_implementation_signals")),
            "excerpt": (ch.get("text") or "").strip(),
        })
        source_refs.setdefault(src_name, {"source": src_name, "type": "servicenow_attachment"})

    # 2. Knowledge Fabric retrieved chunks
    kb_chunks = (kb_meta or {}).get("chunks") or []
    for idx, ch in enumerate(kb_chunks, 1):
        ev_id = f"EV-KF-{idx:02d}"
        src_name = ch.get("source_document") or "knowledge_doc"
        page = ch.get("page_number")
        sec = ch.get("section_heading") or (f"Page {page}" if page is not None else "Document")
        items.append({
            "evidence_id": ev_id,
            "evidence_type": f"knowledge_{ch.get('source_type') or 'reference'}",
            "source_document": src_name,
            "page": page,
            "section": sec,
            "chunk_id": ch.get("chunk_id") or "",
            "retrieval_query": ch.get("retrieval_query") or "",
            "score": float(ch.get("retrieval_score") or 0.0),
            "has_table": bool(ch.get("has_table")),
            "has_impl": bool(ch.get("has_implementation_signals")),
            "excerpt": (ch.get("text") or "").strip(),
        })
        source_refs.setdefault(src_name, {"source": src_name, "type": ch.get("source_type") or "knowledge_fabric"})

    # Sort deterministic chunks: tables & implementation signals with highest relevance first
    items.sort(key=lambda it: (-(1 if it["has_table"] else 0), -(1 if it["has_impl"] else 0), -it["score"]))
    return items, list(source_refs.values())


def _format_evidence_item(item: dict[str, Any]) -> str:
    loc = item["section"]
    if item.get("page") is not None and f"page {item['page']}" not in loc.lower() and f"slide {item['page']}" not in loc.lower():
        loc = f"Page {item['page']} > {loc}"
    chunk_str = f" | Chunk: {item['chunk_id']}" if item.get("chunk_id") else ""
    return (
        f"[{item['evidence_id']} | {item['evidence_type']} | {item['source_document']} > {loc}{chunk_str}]\n"
        f"{item['excerpt']}"
    )


def build_drafter_handoff(
    context_text: str,
    snow_raw_data: Any = None,
    kb_meta: dict[str, Any] | None = None,
    extraction_warnings: list[str] | str | None = None,
    *,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Build a priority-budgeted, evidence-preserving handoff for the Drafter and Reviewer.

    Priority allocation (never blindly truncates from the end):
      1. Request Item core facts (ID, title, RITM variables)
      2. Context Agent Functional Requirements & Business Rules (D, E)
      3. Implementation Evidence Pack (Context Agent Section M + deterministic source chunks)
      4. Data Requirements & Integration Requirements (F, H)
      5. Process Flow, Exception Handling, Reporting/Outputs (G, I, J)
      6. Dependencies, Open Questions, Extraction/Retrieval Warnings (K, L)
      7. Overview, Current State, Desired State (A, B, C)
    """
    budget = max_chars or config.DRAFTER_MAX_CONTEXT_CHARS
    sections = parse_context_sections(context_text)
    data = _safe_load_json(snow_raw_data)

    # Compact Request Item anchor block so Drafter always has exact IDs, names & RITM answers
    ticket_lines: list[str] = []
    task = data.get("task") or {}
    ritm = data.get("requested_item") or {}
    if task:
        ticket_lines.append("### REQUEST ITEM ANCHOR")
        for k in ("number", "short_description", "priority", "assignment_group", "assigned_to", "opened_by", "request_item", "request", "cmdb_ci", "business_service", "u_project"):
            if task.get(k):
                ticket_lines.append(f"- {k}: {task[k]}")
    if ritm:
        for k in ("number", "cat_item", "requested_for"):
            if ritm.get(k):
                ticket_lines.append(f"- ritm.{k}: {ritm[k]}")
    for v in data.get("ritm_variables") or []:
        ticket_lines.append(f"- RITM Variable [{v.get('question', '')}]: {v.get('answer', '')}")
    ticket_anchor = "\n".join(ticket_lines)

    # Warnings block
    warnings_list: list[str] = []
    if isinstance(extraction_warnings, list):
        warnings_list.extend(str(w) for w in extraction_warnings if w)
    elif isinstance(extraction_warnings, str) and extraction_warnings.strip() and extraction_warnings.strip().lower() != "none.":
        warnings_list.append(extraction_warnings.strip())
    for w in data.get("extraction_warnings") or []:
        if str(w) not in warnings_list:
            warnings_list.append(str(w))
    for w in (kb_meta or {}).get("warnings") or []:
        if str(w) not in warnings_list:
            warnings_list.append(str(w))
    warnings_text = "\n".join(f"- {w}" for w in warnings_list) if warnings_list else "None."

    # Deterministic evidence chunks from attachments + Knowledge Fabric
    det_evidence, source_refs = _build_deterministic_evidence_items(data, kb_meta)

    # Context Brief vs Evidence Pack split
    brief_budget = int(budget * 0.55)
    evidence_budget = budget - brief_budget
    budget_trimmed = False

    if "FULL" in sections:
        # Legacy / plain Context Brief fallback
        brief_text = "\n\n".join(p for p in (ticket_anchor, sections["FULL"]) if p)
        if len(brief_text) > brief_budget:
            brief_text = brief_text[:brief_budget]
            budget_trimmed = True
        agent_evidence_section = ""
    else:
        # Strict priority order for Context Brief sections (A..L)
        priority_order = [
            ("ANCHOR", ticket_anchor),
            ("D", sections.get("D", "")),
            ("E", sections.get("E", "")),
            ("F", sections.get("F", "")),
            ("H", sections.get("H", "")),
            ("G", sections.get("G", "")),
            ("I", sections.get("I", "")),
            ("J", sections.get("J", "")),
            ("K", sections.get("K", "")),
            ("L", sections.get("L", "")),
            ("A", sections.get("A", "")),
            ("B", sections.get("B", "")),
            ("C", sections.get("C", "")),
        ]
        chosen_brief: dict[str, str] = {}
        used_brief = 0
        for key, content in priority_order:
            if not content:
                continue
            if used_brief + len(content) + 2 <= brief_budget:
                chosen_brief[key] = content
                used_brief += len(content) + 2
            else:
                budget_trimmed = True
                avail = brief_budget - used_brief - 2
                if avail > 250:
                    chosen_brief[key] = content[:avail] + "\n...[condensed for context budget]"
                    used_brief = brief_budget

        # Re-emit selected brief sections in natural reading order (ANCHOR, A..L)
        display_order = ["ANCHOR", "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L"]
        brief_text = "\n\n".join(chosen_brief[k] for k in display_order if chosen_brief.get(k))
        agent_evidence_section = sections.get("M", "")

        # Any unused brief budget rolls over to the Evidence Pack!
        evidence_budget += max(0, brief_budget - used_brief)

    # Assemble Evidence Pack within evidence_budget:
    # 1) Context Agent's structured Section M evidence items
    # 2) Highest-priority deterministic source chunks (tables/mappings/rules first)
    ev_parts: list[str] = []
    used_ev = 0
    if agent_evidence_section:
        if len(agent_evidence_section) <= evidence_budget:
            ev_parts.append(agent_evidence_section)
            used_ev += len(agent_evidence_section) + 2
        else:
            budget_trimmed = True
            ev_parts.append(agent_evidence_section[:evidence_budget])
            used_ev = evidence_budget

    det_included = 0
    if det_evidence and used_ev < evidence_budget:
        chunk_blocks: list[str] = []
        for item in det_evidence:
            blk = _format_evidence_item(item)
            if used_ev + len(blk) + 2 <= evidence_budget:
                chunk_blocks.append(blk)
                used_ev += len(blk) + 2
                det_included += 1
            else:
                budget_trimmed = True
                # Continue scanning for smaller high-value items that still fit
                continue
        if chunk_blocks:
            ev_parts.append("### SOURCE EVIDENCE CHUNKS (PRIMARY GROUNDING)\n" + "\n\n".join(chunk_blocks))

    if source_refs:
        ref_lines = ["### AVAILABLE SOURCE DOCUMENTS"] + [
            f"- {r['source']} ({r['type']})" for r in source_refs
        ]
        ref_block = "\n".join(ref_lines)
        if used_ev + len(ref_block) + 2 <= evidence_budget + 800:
            ev_parts.append(ref_block)

    evidence_pack_text = "\n\n".join(ev_parts) if ev_parts else "No external document evidence chunks available; rely strictly on ServiceNow Request Item facts and mark missing details TBC."

    # Count structured items for observability
    req_count = len(set(_REQ_ID_RE.findall(brief_text)))
    agent_ev_count = len(set(_EV_ID_RE.findall(agent_evidence_section)))
    oq_section = sections.get("L", "")
    oq_count = len(set(_OQ_ID_RE.findall(oq_section))) or len(
        [ln for ln in oq_section.splitlines() if ln.strip().startswith(("-", "*"))]
    )

    total_chars = len(brief_text) + len(evidence_pack_text) + len(warnings_text)
    metrics = {
        "context_brief_chars": len(brief_text),
        "evidence_pack_chars": len(evidence_pack_text),
        "warnings_chars": len(warnings_text),
        "total_handoff_chars": total_chars,
        "input_token_estimate": estimate_tokens(total_chars),
        "requirements_supplied": req_count,
        "evidence_items_supplied": agent_ev_count + det_included,
        "deterministic_chunks_supplied": det_included,
        "source_references_supplied": len(source_refs),
        "open_questions_supplied": oq_count,
        "warnings_count": len(warnings_list),
        "budget_limit_chars": budget,
        "budget_trimmed": budget_trimmed,
    }

    return {
        "context_brief": brief_text,
        "evidence_pack": evidence_pack_text,
        "warnings": warnings_text,
        "source_references": source_refs,
        "metrics": metrics,
    }
