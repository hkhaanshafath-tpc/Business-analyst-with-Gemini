"""Render a FunctionalDesignDocument into a compact DOCX (target <= 5 pages) with
high-fidelity letterhead preservation and headless PDF conversion.

Rules:
  * Page 1 = title + cover + contacts + version history + approvals (compact tables).
  * Body sections are numbered dynamically and ONLY rendered when they have content,
    so there are never empty or "Not applicable" sections.
  * If `templates/fdd_base.docx` is provided, header/footer letterhead, margins and
    corporate typography are preserved; only sample body text is replaced.
"""

import io
import logging
import os
import shutil
import subprocess
import tempfile
from datetime import date

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor

from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)

BODY_PT = 10
TABLE_PT = 9


def _has_style(doc, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def _tight(p, after: int = 2) -> None:
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(after)


def _heading(doc, text: str, level: int = 1):
    if _has_style(doc, f"Heading {level}"):
        h = doc.add_heading(text, level=level)
        h.paragraph_format.space_before = Pt(8 if level == 1 else 4)
        h.paragraph_format.space_after = Pt(3)
        return h
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.bold, run.font.size = True, Pt(13 if level == 1 else 11)
    _tight(p, 3)
    return p


def _para(doc, text: str) -> None:
    p = doc.add_paragraph(text)
    _tight(p)


def _bullets(doc, items: list[str]) -> None:
    style = "List Bullet" if _has_style(doc, "List Bullet") else None
    for item in items:
        p = doc.add_paragraph(item if style else f"• {item}", style=style)
        _tight(p, 1)


def _numbered(doc, items: list[str]) -> None:
    for i, item in enumerate(items, 1):  # explicit numbers: List Number continues across lists
        p = doc.add_paragraph(f"{i}. {item}")
        _tight(p, 1)


def _sub(doc, title: str) -> None:
    _heading(doc, title, level=2)


def _table(doc, headers: list[str], rows: list[list[str]], widths: list[float] | None = None) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    if _has_style(doc, "Table Grid"):
        table.style = "Table Grid"
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = h
        for r in cell.paragraphs[0].runs:
            r.bold = True
            r.font.size = Pt(TABLE_PT)
    for row in rows:
        cells = table.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = v or ""
            for par in cells[i].paragraphs:
                _tight(par, 0)
                for r in par.runs:
                    r.font.size = Pt(TABLE_PT)
    if widths:
        table.autofit = False
        for row in table.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Inches(w)
    _tight(doc.add_paragraph(), 0)


class _Numberer:
    def __init__(self) -> None:
        self.n = 0

    def next(self, title: str) -> str:
        self.n += 1
        return f"{self.n}. {title}"


def render_fdd_docx(fdd: FunctionalDesignDocument, base_template: str | None = None) -> bytes:
    doc = Document(base_template) if base_template else Document()
    c = fdd.document_cover
    g = fdd.document_governance

    if base_template:
        body = doc.element.body
        for el in list(body):
            if not el.tag.endswith("sectPr"):
                body.remove(el)
        header_p = doc.sections[0].header.paragraphs
        if not header_p or not any(p.text.strip() for p in header_p):
            doc.sections[0].header.paragraphs[0].text = f"{c.confidentiality_classification} | {c.change_request_id}"
            doc.sections[0].header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    else:
        doc.styles["Normal"].font.name = "Calibri"
        doc.styles["Normal"].font.size = Pt(BODY_PT)
        for s in doc.sections:
            s.left_margin = s.right_margin = Inches(0.8)
            s.top_margin = s.bottom_margin = Inches(0.7)
        header = doc.sections[0].header.paragraphs[0]
        header.text = f"{c.confidentiality_classification} | {c.change_request_id}"
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    # ---------------- Page 1: title, cover, governance ----------------
    t = doc.add_paragraph()
    run = t.add_run(c.document_title or "Functional Design Document")
    run.bold, run.font.size = True, Pt(18)
    _tight(t, 2)
    s = doc.add_paragraph()
    r = s.add_run(f"{c.confidentiality_classification} | {c.project_name} / {c.change_request_id} | v{c.document_version}")
    r.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    r.font.size = Pt(9)
    _tight(s, 4)

    if g.contact_list:
        _sub(doc, "Contacts")
        _table(doc, ["Name", "Role", "Team / Group", "Contact"],
               [[x.name, x.role, x.team_or_group, x.contact_details] for x in g.contact_list])
    if g.version_history:
        _sub(doc, "Version History")
        _table(doc, ["Version", "Date", "Author", "Change Summary"],
               [[x.version, x.date, x.author, x.change_summary] for x in g.version_history])
    if g.functional_requirements_approval:
        _sub(doc, "Approval")
        _table(doc, ["Approver", "Role", "Status", "Date"],
               [[x.approver_name, x.role, x.approval_status, x.date] for x in g.functional_requirements_approval])

    num = _Numberer()

    # ---------------- Change Description ----------------
    cd = fdd.change_description
    _heading(doc, num.next("Change Description"), 1)
    _para(doc, cd.summary)
    _sub(doc, "Proposed Solution")
    _para(doc, cd.proposed_solution)
    if cd.in_scope:
        _sub(doc, "In Scope")
        _bullets(doc, cd.in_scope)
    if cd.out_of_scope:
        _sub(doc, "Out of Scope")
        _bullets(doc, cd.out_of_scope)

    # ---------------- Current vs Desired ----------------
    cv = fdd.current_vs_desired
    _heading(doc, num.next("Current vs Desired State"), 1)
    _sub(doc, "Current")
    _para(doc, cv.current_state)
    if cv.gaps:
        _bullets(doc, cv.gaps)
    _sub(doc, "Desired")
    _para(doc, cv.desired_state)

    # ---------------- Functional Requirements ----------------
    if fdd.functional_requirements:
        _heading(doc, num.next("Functional Requirements"), 1)
        _table(
            doc,
            ["ID", "Requirement", "Business Rule", "Source", "UAT"],
            [[r.req_id, f"{r.title}: {r.description}", r.business_rule, r.source_traceability,
              r.linked_test_scenario_id] for r in fdd.functional_requirements],
            widths=[0.5, 2.7, 1.9, 1.3, 0.5],
        )

    # ---------------- Developer Steps ----------------
    if fdd.developer_steps:
        _heading(doc, num.next("Developer Implementation Steps"), 1)
        steps = sorted(fdd.developer_steps, key=lambda x: x.step_no)
        _table(
            doc,
            ["#", "Component", "Action and Details", "Req"],
            [[str(st.step_no), st.component, f"{st.action}. {st.details}".replace("..", "."),
              ", ".join(st.linked_req_ids)] for st in steps],
            widths=[0.35, 1.5, 4.4, 0.65],
        )

    # ---------------- Technical Details (only non-empty parts) ----------------
    td = fdd.technical_details
    parts = [
        ("System Configuration", td.system_configuration_changes),
        ("Data", td.data_changes),
        ("Integration", td.integration_changes),
        ("Reporting Logic", td.reporting_logic_changes),
        ("Dependencies", td.technical_dependencies),
    ]
    if any(items for _, items in parts) or td.field_mapping:
        _heading(doc, num.next("Technical Details"), 1)
        for title, items in parts:
            if items:
                _sub(doc, title)
                _bullets(doc, items)
        if td.field_mapping:
            _sub(doc, "Field Mapping")
            _table(
                doc,
                ["Source", "Source Field", "Target", "Target Field", "Rule", "Source Ref"],
                [[m.source_system, m.source_field, m.target_system, m.target_field,
                  m.transformation_rule, m.source_traceability] for m in td.field_mapping],
            )

    # ---------------- Testing Strategy (format unchanged) ----------------
    ts = fdd.testing_strategy_uat
    _heading(doc, num.next("Testing Strategy (UAT)"), 1)
    _table(
        doc,
        ["ID", "Req Link", "Scenario", "Test Actions", "Expected Result"],
        [[s_.scenario_id, s_.linked_req_id, s_.scenario,
          "\n".join(f"{i}. {a}" for i, a in enumerate(s_.test_actions, 1)), s_.expected_result]
         for s_ in ts.test_scenarios],
    )
    if ts.success_criteria:
        _sub(doc, "Success Criteria")
        _bullets(doc, ts.success_criteria)

    # ---------------- Appendices (only when non-empty) ----------------
    if fdd.open_questions:
        _heading(doc, "Open Questions", 1)
        _bullets(doc, fdd.open_questions)
    if fdd.knowledge_sources:
        _heading(doc, "Sources Referenced", 1)
        _table(doc, ["File / Folder", "Section", "Used For"],
               [[k.file_or_folder, k.section, k.used_for] for k in fdd.knowledge_sources])

    foot = doc.add_paragraph(f"Generated by BA Agent on {date.today().isoformat()} - draft for BA review.")
    foot.runs[0].italic = True
    foot.runs[0].font.size = Pt(8)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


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
