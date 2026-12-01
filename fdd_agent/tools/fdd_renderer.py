"""Render a FunctionalDesignDocument into a compact DOCX (target <= 5 pages, hard cap 6 pages)
with letterhead preservation, Word table pagination polish, progressive page-cap compaction,
and headless PDF conversion.

Rules:
  * Page 1 = title + cover + contacts + version history + approvals (compact tables).
  * Body sections are numbered dynamically and ONLY rendered when they have content,
    so there are never empty or "Not applicable" sections.
  * Never indiscriminately discards implementation details (requirements, developer steps,
    field mappings, process flow, exception handling, UAT) to meet page limits: applies
    progressive layout compaction (spacing -> margins -> font/padding) first.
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
from docx.shared import Inches, Pt, RGBColor

from .. import config
from ..schemas.fdd import FunctionalDesignDocument
from .fdd_checks import word_count

logger = logging.getLogger(__name__)

BODY_PT = 10
TABLE_PT = 9

# Progressive compaction presets (0 = default compact, 1 = tighter layout, 2 = dense emergency fit)
_LAYOUT_PRESETS = {
    0: {"body_pt": 10.0, "table_pt": 9.0, "h1_pt": 12.5, "h2_pt": 10.5, "margin_lr": 0.75, "margin_tb": 0.65,
        "para_after": 2, "bullet_after": 1, "h1_before": 7, "h2_before": 4, "cell_pad": 45},
    1: {"body_pt": 9.5, "table_pt": 8.5, "h1_pt": 11.5, "h2_pt": 10.0, "margin_lr": 0.6, "margin_tb": 0.55,
        "para_after": 1, "bullet_after": 0, "h1_before": 5, "h2_before": 3, "cell_pad": 30},
    2: {"body_pt": 9.0, "table_pt": 8.0, "h1_pt": 11.0, "h2_pt": 9.5, "margin_lr": 0.5, "margin_tb": 0.45,
        "para_after": 0, "bullet_after": 0, "h1_before": 4, "h2_before": 2, "cell_pad": 20},
}


@dataclass
class RenderOutput:
    docx_bytes: bytes
    pdf_bytes: bytes | None
    word_count: int
    estimated_pages: int
    actual_pdf_pages: int | None
    effective_pages: int
    compaction_level: int
    within_target_pages: bool
    within_hard_cap: bool
    within_word_limit: bool
    warnings: list[str] = field(default_factory=list)


def _has_style(doc, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def _tight(p, after: int = 2) -> None:
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(after)


def _set_row_header(row) -> None:
    """Repeat table header row across page breaks in Word/LibreOffice."""
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))


def _set_row_cant_split(row) -> None:
    """Prevent a table row from splitting awkwardly across pages."""
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def _set_table_cell_margins(table, pad_dxa: int) -> None:
    """Set compact top/bottom cell margins so tables fit cleanly within the page cap."""
    tblPr = table._tbl.tblPr
    if tblPr is None:
        return
    tblCellMar = OxmlElement("w:tblCellMar")
    for side, val in (("top", pad_dxa), ("bottom", pad_dxa), ("left", 70), ("right", 70)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tblCellMar.append(node)
    tblPr.append(tblCellMar)


def _heading(doc, text: str, level: int = 1, preset: dict | None = None):
    cfg = preset or _LAYOUT_PRESETS[0]
    if _has_style(doc, f"Heading {level}"):
        h = doc.add_heading(text, level=level)
        h.paragraph_format.space_before = Pt(cfg["h1_before"] if level == 1 else cfg["h2_before"])
        h.paragraph_format.space_after = Pt(2 if level == 1 else 1)
        h.paragraph_format.keep_with_next = True
        return h
    p = doc.add_paragraph()
    p.paragraph_format.keep_with_next = True
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(cfg["h1_pt"] if level == 1 else cfg["h2_pt"])
    _tight(p, 2)
    return p


def _para(doc, text: str, preset: dict | None = None) -> None:
    cfg = preset or _LAYOUT_PRESETS[0]
    p = doc.add_paragraph(text)
    for r in p.runs:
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
        p = doc.add_paragraph(f"{i}. {item}")
        for r in p.runs:
            r.font.size = Pt(cfg["body_pt"])
        _tight(p, cfg["bullet_after"])


def _sub(doc, title: str, preset: dict | None = None) -> None:
    _heading(doc, title, level=2, preset=preset)


def _table(
    doc,
    headers: list[str],
    rows: list[list[str]],
    widths: list[float] | None = None,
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

    if widths:
        table.autofit = False
        for row_obj in table.rows:
            for i, w in enumerate(widths):
                row_obj.cells[i].width = Inches(w)

    # Minimal spacer paragraph after table (avoid wasted vertical space in dense mode)
    if cfg["para_after"] > 0:
        spacer = doc.add_paragraph()
        _tight(spacer, 0)
        spacer.paragraph_format.line_spacing = 0.5


class _Numberer:
    def __init__(self) -> None:
        self.n = 0

    def next(self, title: str) -> str:
        self.n += 1
        return f"{self.n}. {title}"


def estimate_docx_pages(fdd: FunctionalDesignDocument, compaction_level: int = 0) -> int:
    """Layout-aware page count estimate (used alongside exact pypdf count when PDF is available)."""
    words = word_count(fdd)
    td = fdd.technical_details
    table_rows = (
        len(fdd.document_governance.contact_list)
        + len(fdd.document_governance.version_history)
        + len(fdd.document_governance.functional_requirements_approval)
        + len(fdd.functional_requirements)
        + len(fdd.developer_steps)
        + len(td.field_mapping)
        + len(fdd.testing_strategy_uat.test_scenarios)
        + len(fdd.knowledge_sources)
    )
    # Approximate equivalent word-units for table chrome + section breaks
    effective_units = words + table_rows * 12 + 120
    capacity_per_page = {0: 490, 1: 580, 2: 680}.get(compaction_level, 490)
    return max(1, math.ceil(effective_units / capacity_per_page))


def render_fdd_docx(
    fdd: FunctionalDesignDocument,
    base_template: str | None = None,
    compaction_level: int = 0,
) -> bytes:
    """Render an FDD into DOCX bytes. `compaction_level` (0, 1, 2) tightens spacing/margins/font
    progressively to respect the hard page cap without discarding implementation details."""
    level = max(0, min(2, int(compaction_level)))
    preset = _LAYOUT_PRESETS[level]

    doc = Document(base_template) if base_template else Document()
    c = fdd.document_cover
    g = fdd.document_governance

    if base_template:
        body = doc.element.body
        for el in list(body):
            if not el.tag.endswith("sectPr"):
                body.remove(el)
        if level > 0:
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

    # ---------------- Page 1: title, cover, governance ----------------
    t = doc.add_paragraph()
    run = t.add_run(c.document_title or "Functional Design Document")
    run.bold = True
    run.font.size = Pt(16 if level == 0 else (14.5 if level == 1 else 13.5))
    _tight(t, 1)
    s = doc.add_paragraph()
    r = s.add_run(f"{c.confidentiality_classification} | {c.project_name} / {c.change_request_id} | v{c.document_version}")
    r.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    r.font.size = Pt(8.5 if level >= 1 else 9)
    _tight(s, 2 if level >= 1 else 4)

    if g.contact_list:
        _sub(doc, "Contacts", preset)
        _table(
            doc,
            ["Name", "Role", "Team / Group", "Contact"],
            [[x.name, x.role, x.team_or_group, x.contact_details] for x in g.contact_list],
            preset=preset,
        )
    if g.version_history:
        _sub(doc, "Version History", preset)
        _table(
            doc,
            ["Version", "Date", "Author", "Change Summary"],
            [[x.version, x.date, x.author, x.change_summary] for x in g.version_history],
            preset=preset,
        )
    if g.functional_requirements_approval:
        _sub(doc, "Approval", preset)
        _table(
            doc,
            ["Approver", "Role", "Status", "Date"],
            [[x.approver_name, x.role, x.approval_status, x.date] for x in g.functional_requirements_approval],
            preset=preset,
        )

    num = _Numberer()

    # ---------------- 1. Change Description ----------------
    cd = fdd.change_description
    _heading(doc, num.next("Change Description"), 1, preset)
    _para(doc, cd.summary, preset)
    _sub(doc, "Proposed Solution", preset)
    _para(doc, cd.proposed_solution, preset)
    if cd.in_scope:
        _sub(doc, "In Scope", preset)
        _bullets(doc, cd.in_scope, preset)
    if cd.out_of_scope:
        _sub(doc, "Out of Scope", preset)
        _bullets(doc, cd.out_of_scope, preset)

    # ---------------- 2. Current vs Desired ----------------
    cv = fdd.current_vs_desired
    _heading(doc, num.next("Current vs Desired State"), 1, preset)
    _sub(doc, "Current", preset)
    _para(doc, cv.current_state, preset)
    if cv.gaps:
        _bullets(doc, cv.gaps, preset)
    _sub(doc, "Desired", preset)
    _para(doc, cv.desired_state, preset)

    # ---------------- 3. Functional Requirements ----------------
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
            ["ID", "Requirement", "Business Rule", "Source", "UAT"],
            req_rows,
            widths=[0.5, 2.75, 1.85, 1.35, 0.5],
            preset=preset,
        )

    # ---------------- 4. Developer Implementation Steps ----------------
    if fdd.developer_steps:
        _heading(doc, num.next("Developer Implementation Steps"), 1, preset)
        steps = sorted(fdd.developer_steps, key=lambda x: x.step_no)
        step_rows = []
        for st in steps:
            body = f"{st.action}. {st.details}".replace("..", ".")
            if st.evidence_ids:
                body += f" [{', '.join(st.evidence_ids)}]"
            step_rows.append([str(st.step_no), st.component, body, ", ".join(st.linked_req_ids)])
        _table(
            doc,
            ["#", "Component", "Action and Details", "Req"],
            step_rows,
            widths=[0.35, 1.5, 4.45, 0.65],
            preset=preset,
        )

    # ---------------- 5. Technical Details (only non-empty parts) ----------------
    td = fdd.technical_details
    bullet_parts = [
        ("System Configuration", td.system_configuration_changes),
        ("Data", td.data_changes),
        ("Integration", td.integration_changes),
        ("Reporting Logic", td.reporting_logic_changes),
        ("Notifications & Outputs", td.notifications_and_outputs),
        ("Exception Handling", td.exception_handling),
        ("Dependencies", td.technical_dependencies),
        ("Assumptions", td.assumptions),
        ("Implementation Blockers", td.implementation_blockers),
    ]
    has_technical = bool(td.process_flow or td.field_mapping or any(items for _, items in bullet_parts))
    if has_technical:
        _heading(doc, num.next("Technical Details"), 1, preset)
        if td.process_flow:
            _sub(doc, "Process Flow", preset)
            _numbered(doc, td.process_flow, preset)
        for title, items in bullet_parts:
            if items:
                _sub(doc, title, preset)
                _bullets(doc, items, preset)
        if td.field_mapping:
            _sub(doc, "Field Mapping", preset)
            _table(
                doc,
                ["Source", "Source Field", "Target", "Target Field", "Rule", "Source Ref"],
                [
                    [m.source_system, m.source_field, m.target_system, m.target_field,
                     m.transformation_rule, m.source_traceability]
                    for m in td.field_mapping
                ],
                preset=preset,
            )

    # ---------------- 6. Testing Strategy (UAT) ----------------
    ts = fdd.testing_strategy_uat
    _heading(doc, num.next("Testing Strategy (UAT)"), 1, preset)
    uat_rows = []
    for s_ in ts.test_scenarios:
        actions_text = "\n".join(f"{i}. {a}" for i, a in enumerate(s_.test_actions, 1))
        if s_.preconditions:
            actions_text = f"Preconditions: {s_.preconditions}\n{actions_text}"
        uat_rows.append([s_.scenario_id, s_.linked_req_id, s_.scenario, actions_text, s_.expected_result])
    _table(
        doc,
        ["ID", "Req Link", "Scenario", "Test Actions", "Expected Result"],
        uat_rows,
        preset=preset,
    )
    if ts.success_criteria:
        _sub(doc, "Success Criteria", preset)
        _bullets(doc, ts.success_criteria, preset)

    # ---------------- Appendices (only when non-empty) ----------------
    if fdd.open_questions:
        _heading(doc, "Open Questions", 1, preset)
        _bullets(doc, fdd.open_questions, preset)
    if fdd.knowledge_sources:
        _heading(doc, "Sources Referenced", 1, preset)
        src_rows = []
        for k in fdd.knowledge_sources:
            sec_col = k.section
            if k.page_or_slide and k.page_or_slide.lower() not in sec_col.lower():
                sec_col = f"{sec_col} ({k.page_or_slide})" if sec_col else k.page_or_slide
            used_col = k.used_for
            if k.evidence_ids:
                used_col = f"{used_col} [{', '.join(k.evidence_ids)}]"
            src_rows.append([k.file_or_folder, sec_col, used_col])
        _table(doc, ["File / Folder", "Section / Page", "Used For"], src_rows, preset=preset)

    foot = doc.add_paragraph(f"Generated by BA Agent on {date.today().isoformat()} - draft for BA review.")
    foot.runs[0].italic = True
    foot.runs[0].font.size = Pt(7.5 if level >= 1 else 8)
    _tight(foot, 0)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_fdd_with_page_cap(
    fdd: FunctionalDesignDocument,
    base_template: str | None = None,
    *,
    convert_pdf: bool = True,
) -> RenderOutput:
    """Render DOCX (and PDF when available), applying progressive layout compaction if the
    page count exceeds `config.FDD_HARD_MAX_PAGES` without discarding implementation details."""
    words = word_count(fdd)
    hard_cap = config.FDD_HARD_MAX_PAGES
    target_cap = config.FDD_MAX_PAGES
    warnings: list[str] = []

    if words > config.FDD_MAX_WORDS:
        warnings.append(f"Word count ({words}) exceeds configured word limit ({config.FDD_MAX_WORDS}).")

    chosen_level = 0
    docx_bytes = b""
    pdf_bytes: bytes | None = None
    actual_pages: int | None = None
    est_pages = 1
    eff_pages = 1

    for level in (0, 1, 2):
        chosen_level = level
        docx_bytes = render_fdd_docx(fdd, base_template=base_template, compaction_level=level)
        est_pages = estimate_docx_pages(fdd, compaction_level=level)
        pdf_bytes = convert_docx_to_pdf(docx_bytes) if convert_pdf else None
        actual_pages = count_pdf_pages(pdf_bytes) if pdf_bytes else None
        eff_pages = actual_pages if actual_pages is not None else est_pages
        if eff_pages <= hard_cap:
            break
        logger.info(
            "[Renderer] Page count (%d) exceeded hard cap (%d) at compaction level %d; applying tighter layout...",
            eff_pages,
            hard_cap,
            level,
        )

    if chosen_level > 0:
        warnings.append(f"Applied layout compaction level {chosen_level} to fit within {hard_cap}-page cap.")
    if eff_pages > hard_cap:
        warnings.append(
            f"Final page count ({eff_pages}) still exceeds hard cap ({hard_cap}) even after compaction level {chosen_level}."
        )
    elif eff_pages > target_cap:
        warnings.append(f"Final page count ({eff_pages}) is above {target_cap}-page target but within {hard_cap}-page hard cap.")

    return RenderOutput(
        docx_bytes=docx_bytes,
        pdf_bytes=pdf_bytes,
        word_count=words,
        estimated_pages=est_pages,
        actual_pdf_pages=actual_pages,
        effective_pages=eff_pages,
        compaction_level=chosen_level,
        within_target_pages=eff_pages <= target_cap,
        within_hard_cap=eff_pages <= hard_cap,
        within_word_limit=words <= config.FDD_MAX_WORDS,
        warnings=warnings,
    )


def count_pdf_pages(pdf_bytes: bytes) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not count PDF pages: %s", exc)
        return None


def convert_docx_to_pdf(docx_bytes: bytes) -> bytes | None:
    """Converts DOCX bytes to PDF bytes using headless LibreOffice.
    Returns None if LibreOffice is not installed on the system.
    """
    soffice_bin = shutil.which("libreoffice") or shutil.which("soffice")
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
