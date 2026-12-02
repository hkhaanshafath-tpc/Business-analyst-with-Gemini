"""Render a FunctionalDesignDocument into a concise, readable DOCX strictly within 5 pages.

Structure (zero administrative bloat, zero duplicate sections):
  * Compact Document Header (Title, Request Item/Task, Project/BU, Version, Draft Status)
  * 1. Change Overview (merged Change Description + Proposed Solution + In/Out Scope)
  * 2. Current vs Desired State
  * 3. Functional Requirements (compact table)
  * 4. Developer Implementation Steps (numbered actionable steps linked to FR IDs — NOT a table)
  * 5. Technical Design (consolidated; non-empty subsections only; Field Mapping table only when applicable)
  * 6. Dependencies, Assumptions and Open Questions (consolidated bullets)
  * 7. User Acceptance Testing (UAT) (compact table; measurable criteria in Expected Result — no Success Criteria)
  * 8. Sources Referenced (compact table)

Strict 5-page enforcement:
  1. Pre-render content-level deduplication (`deduplicate_fdd`).
  2. Standard readable layout (10pt body / 9pt tables).
  3. If > 5 pages: layout optimization (improved column widths, cell padding, spacing; readable 9.5pt / 8.5pt).
  4. If still > 5 pages: controlled priority-preserving content reduction (Level 1, then Level 2) & re-render.
  5. Post-render validation using exact PDF page count (LibreOffice + pypdf) when available,
     or actual rendered DOCX physical layout measurement (`measure_docx_pages`) otherwise.
"""

from dataclasses import dataclass, field
from datetime import date
import io
import logging
import math
import os
import shutil
import subprocess
import tempfile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.shared import Inches, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

from .. import config
from ..schemas.fdd import FunctionalDesignDocument
from .fdd_checks import deduplicate_fdd, reduce_fdd_for_page_cap, word_count

logger = logging.getLogger(__name__)

BODY_PT = 10
TABLE_PT = 9

# Readable layout presets (never microscopic fonts: body >= 9.5pt, table >= 8.5pt)
_LAYOUT_PRESETS = {
    0: {
        "body_pt": 10.0,
        "table_pt": 9.0,
        "h1_pt": 12.0,
        "h2_pt": 10.5,
        "title_pt": 15.0,
        "margin_lr": 0.70,
        "margin_tb": 0.60,
        "para_after": 2,
        "bullet_after": 1,
        "h1_before": 7,
        "h2_before": 4,
        "cell_pad": 38,
        "table_width": 7.10,
    },
    1: {
        "body_pt": 9.5,
        "table_pt": 8.5,
        "h1_pt": 11.5,
        "h2_pt": 10.0,
        "title_pt": 14.0,
        "margin_lr": 0.55,
        "margin_tb": 0.50,
        "para_after": 1,
        "bullet_after": 0,
        "h1_before": 5,
        "h2_before": 2,
        "cell_pad": 24,
        "table_width": 7.40,
    },
}


@dataclass
class RenderOutput:
    docx_bytes: bytes
    pdf_bytes: bytes | None
    word_count: int
    measured_docx_pages: int
    estimated_pages: int  # kept for backward-compatible attribute access (= measured_docx_pages)
    actual_pdf_pages: int | None
    effective_pages: int
    page_validation_method: str  # "pdf" | "docx_layout"
    compaction_level: int
    reduction_level: int
    redundancies_removed: list[str] = field(default_factory=list)
    within_target_pages: bool = True
    within_hard_cap: bool = True
    within_word_limit: bool = True
    warnings: list[str] = field(default_factory=list)


def _has_style(doc, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def _tight(p, after: int = 2, before: int = 0) -> None:
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)


def _set_row_header(row) -> None:
    """Repeat table header row across page breaks in Word/LibreOffice."""
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))


def _set_row_cant_split(row) -> None:
    """Prevent a table row from splitting across pages."""
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def _set_table_cell_margins(table, pad_dxa: int) -> None:
    tblPr = table._tbl.tblPr
    if tblPr is None:
        return
    tblCellMar = OxmlElement("w:tblCellMar")
    for side, val in (("top", pad_dxa), ("bottom", pad_dxa), ("left", 65), ("right", 65)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tblCellMar.append(node)
    tblPr.append(tblCellMar)


def _shade_cell(cell, fill_hex: str = "EEF2F7") -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tcPr.append(shd)


def _add_bottom_border(paragraph, color_hex: str = "B8C4D4") -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "3")
    bottom.set(qn("w:color"), color_hex)
    pBdr.append(bottom)
    pPr.append(pBdr)


def _heading(doc, text: str, level: int = 1, preset: dict | None = None):
    cfg = preset or _LAYOUT_PRESETS[0]
    if _has_style(doc, f"Heading {level}"):
        h = doc.add_heading(text, level=level)
        h.paragraph_format.space_before = Pt(cfg["h1_before"] if level == 1 else cfg["h2_before"])
        h.paragraph_format.space_after = Pt(2 if level == 1 else 1)
        h.paragraph_format.keep_with_next = True
        for r in h.runs:
            r.font.size = Pt(cfg["h1_pt"] if level == 1 else cfg["h2_pt"])
        return h
    p = doc.add_paragraph()
    p.paragraph_format.keep_with_next = True
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(cfg["h1_pt"] if level == 1 else cfg["h2_pt"])
    _tight(p, 2 if level == 1 else 1, cfg["h1_before"] if level == 1 else cfg["h2_before"])
    return p


def _para(doc, text: str, preset: dict | None = None, *, bold_prefix: str = "") -> None:
    cfg = preset or _LAYOUT_PRESETS[0]
    p = doc.add_paragraph()
    if bold_prefix:
        rb = p.add_run(bold_prefix)
        rb.bold = True
        rb.font.size = Pt(cfg["body_pt"])
    r = p.add_run(text)
    r.font.size = Pt(cfg["body_pt"])
    _tight(p, cfg["para_after"])


def _bullets(doc, items: list[str], preset: dict | None = None) -> None:
    cfg = preset or _LAYOUT_PRESETS[0]
    style = "List Bullet" if _has_style(doc, "List Bullet") else None
    for item in items:
        p = doc.add_paragraph(item if style else f"• {item}", style=style)
        for r in p.runs:
            r.font.size = Pt(cfg["body_pt"])
        _tight(p, cfg["bullet_after"])


def _numbered(doc, items: list[str], preset: dict | None = None) -> None:
    cfg = preset or _LAYOUT_PRESETS[0]
    for i, item in enumerate(items, 1):
        p = doc.add_paragraph()
        r_num = p.add_run(f"{i}. ")
        r_num.bold = True
        r_num.font.size = Pt(cfg["body_pt"])
        r_txt = p.add_run(item)
        r_txt.font.size = Pt(cfg["body_pt"])
        _tight(p, cfg["bullet_after"])


def _sub(doc, title: str, preset: dict | None = None) -> None:
    _heading(doc, title, level=2, preset=preset)


def _scale_widths(ratios: list[float], total_width: float) -> list[float]:
    s = sum(ratios) or 1.0
    return [round(total_width * (r / s), 2) for r in ratios]


def _table(
    doc,
    headers: list[str],
    rows: list[list[str]],
    width_ratios: list[float] | None = None,
    preset: dict | None = None,
) -> None:
    cfg = preset or _LAYOUT_PRESETS[0]
    table = doc.add_table(rows=1, cols=len(headers))
    if _has_style(doc, "Table Grid"):
        table.style = "Table Grid"
    _set_table_cell_margins(table, cfg["cell_pad"])
    _set_row_header(table.rows[0])
    _set_row_cant_split(table.rows[0])

    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        _shade_cell(cell)
        cell.text = h
        for par in cell.paragraphs:
            _tight(par, 0)
            for r in par.runs:
                r.bold = True
                r.font.size = Pt(cfg["table_pt"])

    for row in rows:
        row_obj = table.add_row()
        _set_row_cant_split(row_obj)
        cells = row_obj.cells
        for i, v in enumerate(row):
            cells[i].text = v or ""
            for par in cells[i].paragraphs:
                _tight(par, 0)
                for r in par.runs:
                    r.font.size = Pt(cfg["table_pt"])

    if width_ratios:
        widths = _scale_widths(width_ratios, cfg["table_width"])
        table.autofit = False
        for row_obj in table.rows:
            for i, w in enumerate(widths):
                row_obj.cells[i].width = Inches(w)

    if cfg["para_after"] > 0:
        spacer = doc.add_paragraph()
        _tight(spacer, 0)
        spacer.paragraph_format.line_spacing = 0.4


class _Numberer:
    def __init__(self) -> None:
        self.n = 0

    def next(self, title: str) -> str:
        self.n += 1
        return f"{self.n}. {title}"


# ===================== PHYSICAL DOCX PAGE MEASUREMENT =====================
def _pt_from_length(val, default_pt: float) -> float:
    if val is None:
        return default_pt
    try:
        return float(val.pt)
    except Exception:  # noqa: BLE001
        return default_pt


def _para_font_pt(p: Paragraph, default_pt: float) -> float:
    for r in p.runs:
        if r.font and r.font.size is not None:
            return _pt_from_length(r.font.size, default_pt)
    if p.style and getattr(p.style, "font", None) and p.style.font.size is not None:
        return _pt_from_length(p.style.font.size, default_pt)
    sname = (getattr(p.style, "name", "") or "").lower()
    if "heading 1" in sname:
        return 12.0
    if "heading 2" in sname:
        return 10.5
    return default_pt


def _wrapped_lines(text: str, width_pt: float, font_pt: float) -> int:
    if not text:
        return 1
    # Conservative Calibri proportional character width (~0.52 * font_pt) to avoid undercounting pages
    chars_per_line = max(8, int(width_pt / max(3.5, font_pt * 0.52)))
    total = 0
    for segment in text.splitlines() or [""]:
        seg = segment.strip()
        if not seg:
            total += 1
            continue
        # Word-wrap simulation
        line_len = 0
        lines_in_seg = 1
        for word in seg.split():
            wlen = len(word)
            if line_len == 0:
                if wlen > chars_per_line:
                    lines_in_seg += (wlen - 1) // chars_per_line
                    line_len = wlen % chars_per_line
                else:
                    line_len = wlen
            elif line_len + 1 + wlen <= chars_per_line:
                line_len += 1 + wlen
            else:
                lines_in_seg += 1
                if wlen > chars_per_line:
                    lines_in_seg += (wlen - 1) // chars_per_line
                    line_len = wlen % chars_per_line
                else:
                    line_len = wlen
        total += lines_in_seg
    return max(1, total)


def _table_cell_pad_pt(tbl: Table) -> tuple[float, float]:
    """Return (vertical_pad_pt, horizontal_pad_pt) from w:tblCellMar (in dxa; 20 dxa = 1 pt)."""
    tblPr = tbl._tbl.tblPr
    top = bottom = 2.0
    left = right = 3.5
    if tblPr is not None:
        mar = tblPr.find(qn("w:tblCellMar"))
        if mar is not None:
            for side, default in (("top", 40), ("bottom", 40), ("left", 70), ("right", 70)):
                el = mar.find(qn(f"w:{side}"))
                if el is not None and el.get(qn("w:w")):
                    pts = int(el.get(qn("w:w"))) / 20.0
                    if side == "top":
                        top = pts
                    elif side == "bottom":
                        bottom = pts
                    elif side == "left":
                        left = pts
                    elif side == "right":
                        right = pts
    return (top + bottom), (left + right)


def measure_docx_pages(docx_bytes: bytes) -> int:
    """Measure the physical page count of an actual rendered DOCX file by simulating page layout
    directly from the document's XML geometry (page size, margins, paragraph fonts/spacing,
    table column widths, cell padding, cantSplit row breaks, and repeated tblHeader rows)."""
    doc = Document(io.BytesIO(docx_bytes))
    sec = doc.sections[0]
    page_h = _pt_from_length(sec.page_height, 792.0)   # 11 in
    page_w = _pt_from_length(sec.page_width, 612.0)    # 8.5 in
    top_m = _pt_from_length(sec.top_margin, 43.2)
    bot_m = _pt_from_length(sec.bottom_margin, 43.2)
    left_m = _pt_from_length(sec.left_margin, 50.4)
    right_m = _pt_from_length(sec.right_margin, 50.4)

    # Reserve ~18pt for header/footer clearance
    usable_h = max(200.0, page_h - top_m - bot_m - 18.0)
    usable_w = max(200.0, page_w - left_m - right_m)
    default_body_pt = _pt_from_length(getattr(doc.styles["Normal"].font, "size", None), 10.0)

    pages = 1
    y = 0.0

    def advance(height_pt: float) -> None:
        nonlocal pages, y
        if y > 0 and y + height_pt > usable_h:
            pages += 1
            y = height_pt
        else:
            y += height_pt
            while y > usable_h:
                pages += 1
                y -= usable_h

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            # Explicit hard page break
            if child.findall(f".//{qn('w:br')}[@{qn('w:type')}='page']") or p.paragraph_format.page_break_before:
                if y > 0:
                    pages += 1
                    y = 0.0
            fpt = _para_font_pt(p, default_body_pt)
            sb = _pt_from_length(p.paragraph_format.space_before, 0.0)
            sa = _pt_from_length(p.paragraph_format.space_after, 2.0)
            txt = p.text or ""
            if not txt.strip():
                ls = p.paragraph_format.line_spacing
                h = (fpt * (ls if isinstance(ls, (int, float)) else 0.5)) + sb + sa
                advance(h)
                continue
            indent_pt = 18.0 if "list" in (getattr(p.style, "name", "") or "").lower() else 0.0
            nlines = _wrapped_lines(txt, max(80.0, usable_w - indent_pt), fpt)
            h = sb + (nlines * fpt * 1.18) + sa
            advance(h)

        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            if not tbl.rows:
                continue
            vpad, hpad = _table_cell_pad_pt(tbl)
            ncols = len(tbl.rows[0].cells)

            # Read actual column widths from first row cells (fallback: equal split)
            col_widths_pt: list[float] = []
            for cell in tbl.rows[0].cells:
                w_pt = _pt_from_length(cell.width, 0.0)
                if w_pt <= 0:
                    tcW = cell._tc.tcPr.find(qn("w:tcW")) if cell._tc.tcPr is not None else None
                    if tcW is not None and tcW.get(qn("w:w")):
                        w_pt = int(tcW.get(qn("w:w"))) / 20.0
                col_widths_pt.append(w_pt if w_pt > 10.0 else (usable_w / max(1, ncols)))

            def row_height(row_obj) -> float:
                max_h = 0.0
                for ci, cell in enumerate(row_obj.cells):
                    cw = max(28.0, col_widths_pt[min(ci, len(col_widths_pt) - 1)] - hpad)
                    cell_h = 0.0
                    for cp in cell.paragraphs:
                        cfpt = _para_font_pt(cp, 9.0)
                        csb = _pt_from_length(cp.paragraph_format.space_before, 0.0)
                        csa = _pt_from_length(cp.paragraph_format.space_after, 0.0)
                        lines = _wrapped_lines(cp.text or "", cw, cfpt)
                        cell_h += csb + (lines * cfpt * 1.16) + csa
                    max_h = max(max_h, cell_h)
                return max_h + vpad + 1.5  # +1.5pt for grid border

            header_trPr = tbl.rows[0]._tr.trPr
            repeats_header = header_trPr is not None and header_trPr.find(qn("w:tblHeader")) is not None
            header_h = row_height(tbl.rows[0])

            for r_idx, row_obj in enumerate(tbl.rows):
                rh = header_h if r_idx == 0 else row_height(row_obj)
                if y > 0 and y + rh > usable_h:
                    pages += 1
                    y = 0.0
                    # If a data row pushes onto a new page and header repeats, account for repeated header
                    if r_idx > 0 and repeats_header:
                        y += header_h
                y += rh
                while y > usable_h:
                    pages += 1
                    y -= usable_h

    return max(1, pages)


def estimate_docx_pages(fdd: FunctionalDesignDocument, compaction_level: int = 0) -> int:
    """Measure rendered DOCX physical pages at the given layout level (replaces naive word divisor)."""
    return measure_docx_pages(render_fdd_docx(fdd, compaction_level=compaction_level))


# ===================== REFINED DOCX RENDERER =====================
def render_fdd_docx(
    fdd: FunctionalDesignDocument,
    base_template: str | None = None,
    compaction_level: int = 0,
) -> bytes:
    """Render an FDD into concise, developer-friendly DOCX bytes.

    Removes Contacts, Approval, Version History, duplicate Proposed Solution, and standalone
    Success Criteria; formats Developer Implementation as numbered steps; consolidates
    Technical Design and Dependencies/Assumptions/Open Questions.
    """
    level = max(0, min(1, int(compaction_level)))
    preset = _LAYOUT_PRESETS[level]

    doc = Document(base_template) if base_template else Document()
    c = fdd.document_cover

    if base_template:
        body = doc.element.body
        for el in list(body):
            if not el.tag.endswith("sectPr"):
                body.remove(el)
        for s in doc.sections:
            s.left_margin = s.right_margin = Inches(preset["margin_lr"])
            s.top_margin = s.bottom_margin = Inches(preset["margin_tb"])
        header_p = doc.sections[0].header.paragraphs
        if not header_p or not any(p.text.strip() for p in header_p):
            doc.sections[0].header.paragraphs[0].text = f"{c.confidentiality_classification} | {c.change_request_id}"
            doc.sections[0].header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    else:
        doc.styles["Normal"].font.name = "Calibri"
        doc.styles["Normal"].font.size = Pt(preset["body_pt"])
        for s in doc.sections:
            s.left_margin = s.right_margin = Inches(preset["margin_lr"])
            s.top_margin = s.bottom_margin = Inches(preset["margin_tb"])
        header = doc.sections[0].header.paragraphs[0]
        header.text = f"{c.confidentiality_classification} | {c.change_request_id}"
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    # ---------------- Compact Document Header (NO Contacts / Approval / Version History) ----------------
    title_p = doc.add_paragraph()
    title_run = title_p.add_run(c.document_title or "Functional Design Document")
    title_run.bold = True
    title_run.font.size = Pt(preset["title_pt"])
    _tight(title_p, 1)

    status_label = c.document_status or "Draft"
    ver_clean = c.document_version.replace("(Draft)", "").strip() or "0.1"
    meta_parts = [
        c.confidentiality_classification,
        f"Request: {c.change_request_id}",
    ]
    if c.project_name and c.project_name.strip().upper() != "TBC":
        meta_parts.append(f"Project / BU: {c.project_name}")
    meta_parts.append(f"Version: {ver_clean}")
    meta_parts.append(f"Status: {status_label}")

    meta_p = doc.add_paragraph()
    meta_run = meta_p.add_run(" | ".join(meta_parts))
    meta_run.font.color.rgb = RGBColor(0x99, 0x00, 0x00)
    meta_run.font.size = Pt(8.5)
    _tight(meta_p, 4 if level == 0 else 2)
    _add_bottom_border(meta_p)

    num = _Numberer()

    # ---------------- 1. Change Overview (merged Change Description + Proposed Solution) ----------------
    cd = fdd.change_description
    _heading(doc, num.next("Change Overview"), 1, preset)
    _para(doc, cd.summary, preset)
    if cd.in_scope:
        _para(doc, ", ".join(cd.in_scope) if len(cd.in_scope) <= 2 else "", preset, bold_prefix="In Scope: ") if len(cd.in_scope) <= 2 else None
        if len(cd.in_scope) > 2:
            _sub(doc, "In Scope", preset)
            _bullets(doc, cd.in_scope, preset)
    if cd.out_of_scope:
        if len(cd.out_of_scope) <= 2:
            _para(doc, "; ".join(cd.out_of_scope), preset, bold_prefix="Out of Scope: ")
        else:
            _sub(doc, "Out of Scope", preset)
            _bullets(doc, cd.out_of_scope, preset)

    # ---------------- 2. Current vs Desired State ----------------
    cv = fdd.current_vs_desired
    _heading(doc, num.next("Current vs Desired State"), 1, preset)
    _para(doc, cv.current_state, preset, bold_prefix="Current State: ")
    if cv.gaps:
        _bullets(doc, cv.gaps, preset)
    _para(doc, cv.desired_state, preset, bold_prefix="Desired State: ")

    # ---------------- 3. Functional Requirements (Compact Table) ----------------
    if fdd.functional_requirements:
        _heading(doc, num.next("Functional Requirements"), 1, preset)
        req_rows = []
        for req in fdd.functional_requirements:
            desc_parts = [f"{req.title}: {req.description}"]
            if req.trigger_or_condition:
                desc_parts.append(f"Trigger: {req.trigger_or_condition}")
            if req.expected_behaviour:
                desc_parts.append(f"Expected: {req.expected_behaviour}")
            src_txt = req.source_traceability
            if req.evidence_ids:
                ev_str = ", ".join(req.evidence_ids)
                if ev_str not in src_txt:
                    src_txt = f"{src_txt} [{ev_str}]"
            req_rows.append([
                req.req_id,
                "\n".join(desc_parts),
                req.business_rule,
                src_txt,
                req.linked_test_scenario_id,
            ])
        _table(
            doc,
            ["ID", "Requirement & Behaviour", "Business Rules", "Source", "UAT"],
            req_rows,
            width_ratios=[0.50, 2.75, 1.95, 1.40, 0.50],
            preset=preset,
        )

    # ---------------- 4. Developer Implementation Steps (Numbered Steps — NOT a table) ----------------
    if fdd.developer_steps:
        _heading(doc, num.next("Developer Implementation Steps"), 1, preset)
        steps = sorted(fdd.developer_steps, key=lambda x: x.step_no)
        for idx, st in enumerate(steps, 1):
            req_refs = ", ".join(st.linked_req_ids)
            step_header = doc.add_paragraph()
            step_header.paragraph_format.keep_with_next = True
            h_run = step_header.add_run(f"{idx}. {st.action} — {req_refs}")
            h_run.bold = True
            h_run.font.size = Pt(preset["body_pt"])
            _tight(step_header, 0, 3 if idx > 1 else 1)

            detail_p = doc.add_paragraph()
            detail_p.paragraph_format.left_indent = Inches(0.20)
            if st.component:
                c_run = detail_p.add_run(f"Component: {st.component}. ")
                c_run.italic = True
                c_run.font.size = Pt(preset["body_pt"])
            body_txt = st.details.strip()
            if st.evidence_ids:
                ev_str = ", ".join(st.evidence_ids)
                if ev_str not in body_txt:
                    body_txt = f"{body_txt} [{ev_str}]"
            d_run = detail_p.add_run(body_txt)
            d_run.font.size = Pt(preset["body_pt"])
            _tight(detail_p, preset["para_after"])

    # ---------------- 5. Technical Design (Consolidated; non-empty subsections only) ----------------
    td = fdd.technical_details
    reporting_and_outputs = list(td.reporting_logic_changes or []) + list(td.notifications_and_outputs or [])
    has_tech_design = bool(
        td.process_flow
        or td.system_configuration_changes
        or td.data_changes
        or td.field_mapping
        or td.integration_changes
        or reporting_and_outputs
        or td.exception_handling
    )
    if has_tech_design:
        _heading(doc, num.next("Technical Design"), 1, preset)
        if td.process_flow:
            _sub(doc, "Process Flow", preset)
            _numbered(doc, td.process_flow, preset)
        if td.system_configuration_changes:
            _sub(doc, "System Configuration", preset)
            _bullets(doc, td.system_configuration_changes, preset)
        if td.data_changes or td.field_mapping:
            _sub(doc, "Data and Field Mapping", preset)
            if td.data_changes:
                _bullets(doc, td.data_changes, preset)
            if td.field_mapping:
                _table(
                    doc,
                    ["Source System", "Source Field", "Target System", "Target Field", "Transformation / Rule", "Source Reference"],
                    [
                        [m.source_system, m.source_field, m.target_system, m.target_field,
                         m.transformation_rule, m.source_traceability]
                        for m in td.field_mapping
                    ],
                    width_ratios=[1.0, 1.15, 1.0, 1.15, 1.65, 1.15],
                    preset=preset,
                )
        if td.integration_changes:
            _sub(doc, "Integration Details", preset)
            _bullets(doc, td.integration_changes, preset)
        if reporting_and_outputs:
            _sub(doc, "Reporting and Outputs", preset)
            _bullets(doc, reporting_and_outputs, preset)
        if td.exception_handling:
            _sub(doc, "Exception Handling", preset)
            _bullets(doc, td.exception_handling, preset)

    # ---------------- 6. Dependencies, Assumptions and Open Questions (Consolidated Bullets) ----------------
    open_and_blockers = [f"[Blocker] {b}" for b in (td.implementation_blockers or [])] + list(fdd.open_questions or [])
    if td.technical_dependencies or td.assumptions or open_and_blockers:
        _heading(doc, num.next("Dependencies, Assumptions and Open Questions"), 1, preset)
        if td.technical_dependencies:
            _sub(doc, "Dependencies", preset)
            _bullets(doc, td.technical_dependencies, preset)
        if td.assumptions:
            _sub(doc, "Assumptions", preset)
            _bullets(doc, td.assumptions, preset)
        if open_and_blockers:
            _sub(doc, "Open Questions / Implementation Blockers", preset)
            _bullets(doc, open_and_blockers, preset)

    # ---------------- 7. User Acceptance Testing (UAT) — NO standalone Success Criteria ----------------
    ts = fdd.testing_strategy_uat
    _heading(doc, num.next("User Acceptance Testing (UAT)"), 1, preset)
    uat_rows = []
    for s_ in ts.test_scenarios:
        actions_text = "\n".join(f"{i}. {a}" for i, a in enumerate(s_.test_actions, 1))
        if s_.preconditions:
            actions_text = f"Preconditions: {s_.preconditions}\n{actions_text}"
        uat_rows.append([s_.scenario_id, s_.linked_req_id, s_.scenario, actions_text, s_.expected_result])
    _table(
        doc,
        ["Test ID", "Req ID", "Scenario", "Test Actions / Preconditions", "Expected Result"],
        uat_rows,
        width_ratios=[0.55, 0.55, 1.50, 2.55, 1.95],
        preset=preset,
    )

    # ---------------- 8. Sources Referenced (Compact Table) ----------------
    if fdd.knowledge_sources:
        _heading(doc, num.next("Sources Referenced"), 1, preset)
        src_rows = []
        for k in fdd.knowledge_sources:
            sec_col = k.section
            if k.page_or_slide and k.page_or_slide.lower() not in sec_col.lower():
                sec_col = f"{sec_col} ({k.page_or_slide})" if sec_col else k.page_or_slide
            used_col = k.used_for
            if k.evidence_ids:
                used_col = f"{used_col} [{', '.join(k.evidence_ids)}]"
            src_rows.append([k.file_or_folder, sec_col, used_col])
        _table(
            doc,
            ["Source Document", "Page / Section", "Relevant Area"],
            src_rows,
            width_ratios=[2.55, 1.95, 2.60],
            preset=preset,
        )

    foot = doc.add_paragraph(f"Generated by BA Agent on {date.today().isoformat()} — AI-generated draft for BA review.")
    foot.runs[0].italic = True
    foot.runs[0].font.size = Pt(8)
    _tight(foot, 0, 2)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_fdd_with_page_cap(
    fdd: FunctionalDesignDocument,
    base_template: str | None = None,
    *,
    convert_pdf: bool = True,
) -> RenderOutput:
    """Render DOCX (and PDF when available), strictly enforcing the 5-page hard cap:

    1. Run content-level deduplication (`deduplicate_fdd`).
    2. Render with clean standard layout (Level 0) and validate actual rendered page count.
    3. If > hard_cap: re-render with improved layout/spacing/widths (Level 1, readable 9.5pt/8.5pt).
    4. If still > hard_cap: apply controlled content reduction (Pass 1, then Pass 2) and re-render.
    """
    hard_cap = min(config.FDD_MAX_PAGES, config.FDD_HARD_MAX_PAGES)
    warnings: list[str] = []

    # Step 1: Intelligent pre-render redundancy cleanup (preserves all unique details)
    active_fdd, redundancies_removed = deduplicate_fdd(fdd)

    # Attempt sequence: (layout_level, reduction_level)
    attempts = [
        (0, 0),  # Clean standard layout
        (1, 0),  # Improved column widths, cell padding, spacing (readable 9.5pt/8.5pt)
        (1, 1),  # Controlled content reduction Pass 1 + improved layout
        (1, 2),  # Controlled content reduction Pass 2 + improved layout
    ]

    chosen_layout = 0
    chosen_reduction = 0
    docx_bytes = b""
    pdf_bytes: bytes | None = None
    actual_pages: int | None = None
    measured_pages = 1
    eff_pages = 1
    validation_method = "docx_layout"
    final_words = word_count(active_fdd)

    for layout_lvl, red_lvl in attempts:
        chosen_layout = layout_lvl
        chosen_reduction = red_lvl
        if red_lvl == 0:
            candidate = active_fdd
        else:
            candidate, red_notes = reduce_fdd_for_page_cap(active_fdd, reduction_level=red_lvl)
            for n in red_notes:
                if n not in redundancies_removed:
                    redundancies_removed.append(n)

        final_words = word_count(candidate)
        docx_bytes = render_fdd_docx(candidate, base_template=base_template, compaction_level=layout_lvl)
        measured_pages = measure_docx_pages(docx_bytes)
        pdf_bytes = convert_docx_to_pdf(docx_bytes) if convert_pdf else None
        actual_pages = count_pdf_pages(pdf_bytes) if pdf_bytes else None

        if actual_pages is not None:
            eff_pages = actual_pages
            validation_method = "pdf"
        else:
            eff_pages = measured_pages
            validation_method = "docx_layout"

        if eff_pages <= hard_cap:
            break
        logger.info(
            "[Renderer] Validated page count (%d via %s) exceeded strict %d-page cap at layout=%d, reduction=%d.",
            eff_pages,
            validation_method,
            hard_cap,
            layout_lvl,
            red_lvl,
        )

    if final_words > config.FDD_MAX_WORDS:
        warnings.append(f"Word count ({final_words}) exceeds configured word limit ({config.FDD_MAX_WORDS}).")
    if chosen_layout > 0:
        warnings.append(f"Applied layout optimization (level {chosen_layout}) for strict {hard_cap}-page compliance.")
    if chosen_reduction > 0:
        warnings.append(f"Applied controlled content reduction (pass {chosen_reduction}) to fit within {hard_cap} pages.")
    if eff_pages > hard_cap:
        warnings.append(
            f"Final validated page count ({eff_pages} via {validation_method}) still exceeds strict {hard_cap}-page cap."
        )

    return RenderOutput(
        docx_bytes=docx_bytes,
        pdf_bytes=pdf_bytes,
        word_count=final_words,
        measured_docx_pages=measured_pages,
        estimated_pages=measured_pages,
        actual_pdf_pages=actual_pages,
        effective_pages=eff_pages,
        page_validation_method=validation_method,
        compaction_level=chosen_layout,
        reduction_level=chosen_reduction,
        redundancies_removed=redundancies_removed,
        within_target_pages=eff_pages <= config.FDD_MAX_PAGES,
        within_hard_cap=eff_pages <= hard_cap,
        within_word_limit=final_words <= config.FDD_MAX_WORDS,
        warnings=warnings,
    )


def count_pdf_pages(pdf_bytes: bytes) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not count PDF pages: %s", exc)
        return None


def _find_libreoffice() -> str | None:
    found = shutil.which("libreoffice") or shutil.which("soffice")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def convert_docx_to_pdf(docx_bytes: bytes) -> bytes | None:
    """Converts DOCX bytes to PDF bytes using headless LibreOffice.
    Returns None if LibreOffice is not installed on the system.
    """
    soffice_bin = _find_libreoffice()
    if not soffice_bin:
        logger.info("LibreOffice (libreoffice/soffice) not found on PATH; PDF generation skipped.")
        return None

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = os.path.join(tmpdir, "document.docx")
            with open(in_file, "wb") as f:
                f.write(docx_bytes)

            cmd = [
                soffice_bin,
                "--headless",
                "--convert-to", "pdf",
                "--outdir", tmpdir,
                in_file,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            if res.returncode != 0:
                logger.warning("LibreOffice PDF conversion failed: %s", res.stderr.decode(errors="ignore"))
                return None

            out_file = os.path.join(tmpdir, "document.pdf")
            if os.path.exists(out_file):
                with open(out_file, "rb") as f:
                    return f.read()
    except Exception as exc:  # noqa: BLE001
        logger.warning("PDF conversion encountered an error: %s", exc)

    return None
