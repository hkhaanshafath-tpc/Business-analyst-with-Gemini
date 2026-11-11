"""Render a FunctionalDesignDocument into a DOCX following the BA master template,
with high-fidelity letterhead preservation and headless PDF conversion.

Layout is controlled by code -> identical structure and formatting every time.
If `templates/fdd_base.docx` is provided:
  * Company logo, header/footer letterhead, page margins and corporate typography
    are 100% preserved.
  * Only sample body text is cleared and replaced with the generated FDD content.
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
from docx.shared import Pt, RGBColor

from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)


def _has_style(doc, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def _heading(doc, text: str, level: int = 1):
    if _has_style(doc, f"Heading {level}"):
        return doc.add_heading(text, level=level)
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.bold, run.font.size = True, Pt(16 if level == 1 else 13)
    return p


def _bullets(doc, items: list[str]) -> None:
    style = "List Bullet" if _has_style(doc, "List Bullet") else None
    for item in items:
        doc.add_paragraph(item if style else f"• {item}", style=style)


def _numbered(doc, items: list[str]) -> None:
    style = "List Number" if _has_style(doc, "List Number") else None
    for i, item in enumerate(items, 1):
        doc.add_paragraph(item if style else f"{i}. {item}", style=style)


def _sub(doc, title: str) -> None:
    _heading(doc, title, level=2)


def _table(doc, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    if _has_style(doc, "Table Grid"):
        table.style = "Table Grid"
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = h
        for r in cell.paragraphs[0].runs:
            r.bold = True
    for row in rows:
        cells = table.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = v or ""
    doc.add_paragraph()


def render_fdd_docx(fdd: FunctionalDesignDocument, base_template: str | None = None) -> bytes:
    doc = Document(base_template) if base_template else Document()
    c = fdd.document_cover

    if base_template:
        # Clear body paragraphs and tables, but PRESERVE sectPr (which holds
        # header/footer letterheads, images, margins, and page settings).
        body = doc.element.body
        for el in list(body):
            if not el.tag.endswith("sectPr"):
                body.remove(el)

        # Only add a header reference line if the template's header is empty
        # so we don't displace or overwrite any corporate letterhead graphic.
        header_p = doc.sections[0].header.paragraphs
        if not header_p or not any(p.text.strip() for p in header_p):
            doc.sections[0].header.paragraphs[0].text = f"{c.confidentiality_classification} | {c.change_request_id}"
            doc.sections[0].header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    else:
        doc.styles["Normal"].font.name = "Calibri"
        doc.styles["Normal"].font.size = Pt(10.5)
        header = doc.sections[0].header.paragraphs[0]
        header.text = f"{c.confidentiality_classification} | {c.change_request_id}"
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    # Cover Title block
    t = doc.add_paragraph()
    run = t.add_run("Functional Design Document")
    run.bold, run.font.size = True, Pt(22)
    s = doc.add_paragraph()
    r = s.add_run(f"{c.confidentiality_classification} | {c.project_name} / {c.change_request_id}")
    r.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)

    # 1. Document Cover
    _heading(doc, "1. Document Cover", level=1)
    _table(doc, ["Item", "Value"], [
        ["Document title", c.document_title],
        ["Change Request / Task ID", c.change_request_id],
        ["Project name", c.project_name],
        ["Document version", c.document_version],
        ["Confidentiality classification", c.confidentiality_classification],
    ])

    # 2. Document Governance
    g = fdd.document_governance
    _heading(doc, "2. Document Governance", level=1)
    _sub(doc, "Contact List")
    _table(doc, ["Name", "Role", "Team / Group", "Contact"],
           [[x.name, x.role, x.team_or_group, x.contact_details] for x in g.contact_list])
    _sub(doc, "Version History")
    _table(doc, ["Version", "Date", "Author", "Change Summary"],
           [[x.version, x.date, x.author, x.change_summary] for x in g.version_history])
    _sub(doc, "Functional Requirements Approval")
    _table(doc, ["Approver", "Role", "Status", "Date"],
           [[x.approver_name, x.role, x.approval_status, x.date] for x in g.functional_requirements_approval])

    # 3. Change Description
    cd = fdd.change_description
    _heading(doc, "3. Change Description", level=1)
    _sub(doc, "Change Description"); doc.add_paragraph(cd.change_description)
    _sub(doc, "Remedy / Proposed Solution"); doc.add_paragraph(cd.remedy_proposed_solution)
    _sub(doc, "Functional Scope"); _bullets(doc, cd.functional_scope)
    _sub(doc, "Technical Scope"); _bullets(doc, cd.technical_scope)

    # 4. Current Process & Functionality
    cp = fdd.current_process_and_functionality
    _heading(doc, "4. Current Process & Functionality", level=1)
    _sub(doc, "Current Situation"); doc.add_paragraph(cp.current_situation)
    _sub(doc, "Existing Process"); _numbered(doc, cp.existing_process)
    _sub(doc, "Existing System Behaviour"); doc.add_paragraph(cp.existing_system_behaviour)
    _sub(doc, "Deficiencies / Identified Gaps"); _bullets(doc, cp.deficiencies_identified_gaps)

    # 5. Desired Situation (Requirements Traceability Matrix)
    ds = fdd.desired_situation
    _heading(doc, "5. Desired Situation", level=1)
    _sub(doc, "Business Objectives"); _bullets(doc, ds.business_objectives)
    _sub(doc, "Expected Outcomes"); _bullets(doc, ds.expected_outcomes)
    _sub(doc, "Functional Requirements & Traceability Matrix")
    req_rows = [
        [
            r.req_id,
            f"{r.title}\n{r.description}",
            r.business_rule,
            r.source_traceability,
            r.linked_test_scenario_id,
        ]
        for r in ds.functional_requirements
    ]
    _table(doc, ["Req ID", "Requirement Statement", "Business Rule", "Source Traceability", "UAT Ref"], req_rows)

    # 6. Technical / System Changes
    tc = fdd.technical_system_changes
    _heading(doc, "6. Technical / System Changes", level=1)
    for title, items in [
        ("System Configuration Changes", tc.system_configuration_changes),
        ("Data Changes", tc.data_changes),
        ("Integration Changes", tc.integration_changes),
        ("Reporting Logic Changes", tc.reporting_logic_changes),
        ("Technical Dependencies", tc.technical_dependencies),
    ]:
        _sub(doc, title); _bullets(doc, items)

    # 7. Reporting & Configuration Details
    rc = fdd.reporting_and_configuration_details
    _heading(doc, "7. Reporting & Configuration Details", level=1)
    _sub(doc, "Report Modifications"); _bullets(doc, rc.report_modifications)
    _sub(doc, "Field Mapping")
    if rc.field_mapping:
        _table(
            doc,
            ["Source System", "Source Field", "Target System", "Target Field", "Transformation", "Traceability"],
            [[m.source_system, m.source_field, m.target_system, m.target_field, m.transformation_rule, m.source_traceability]
             for m in rc.field_mapping],
        )
    else:
        doc.add_paragraph("Not applicable")
    _sub(doc, "Data Flow"); _numbered(doc, rc.data_flow)
    _sub(doc, "Configuration Rules"); _bullets(doc, rc.configuration_rules)

    # 8. Testing Strategy (UAT)
    ts = fdd.testing_strategy_uat
    _heading(doc, "8. Testing Strategy (UAT)", level=1)
    _sub(doc, "Test Scenarios, Actions & Expected Results")
    _table(
        doc,
        ["ID", "Req Link", "Scenario", "Test Actions", "Expected Result"],
        [[s.scenario_id, s.linked_req_id, s.scenario,
          "\n".join(f"{i}. {a}" for i, a in enumerate(s.test_actions, 1)), s.expected_result]
         for s in ts.test_scenarios],
    )
    _sub(doc, "Success Criteria"); _bullets(doc, ts.success_criteria)

    # 9. Final Acceptance Criteria
    ac = fdd.final_acceptance_criteria
    _heading(doc, "9. Final Acceptance Criteria", level=1)
    for title, items in [
        ("Functional Validation", ac.functional_validation),
        ("Data Integrity", ac.data_integrity),
        ("Business Compliance", ac.business_compliance),
        ("Reporting Accuracy", ac.reporting_accuracy),
        ("Historical Data Validation", ac.historical_data_validation),
    ]:
        _sub(doc, title); _bullets(doc, items)

    # Appendices
    _heading(doc, "Appendix A - Open Questions", level=1)
    _bullets(doc, fdd.open_questions or ["None"])
    _heading(doc, "Appendix B - Source References", level=1)
    _bullets(doc, fdd.source_references)
    foot = doc.add_paragraph(f"Generated by BA Agent on {date.today().isoformat()} - draft for BA review.")
    foot.runs[0].italic = True

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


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
