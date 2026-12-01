"""Phase 10 tests: Extraction observability & relevance-aware ServiceNow attachment processing."""

import io
import zipfile

from docx import Document
from pypdf import PdfWriter
import pytest

from fdd_agent.tools.attachments import build_ticket_query_text, process_attachments
from fdd_agent.tools.extract import extract_document


def _make_docx_bytes(sections: list[tuple[str, str, list[list[str]] | None]]) -> bytes:
    """Create a real DOCX with Word Heading styles and interleaved tables."""
    doc = Document()
    for heading, para, table_rows in sections:
        if heading:
            doc.add_heading(heading, level=1)
        if para:
            doc.add_paragraph(para)
        if table_rows:
            tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
            for r_i, row in enumerate(table_rows):
                for c_i, val in enumerate(row):
                    tbl.rows[r_i].cells[c_i].text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_blank_pdf_bytes(num_pages: int = 2) -> bytes:
    w = PdfWriter()
    for _ in range(num_pages):
        w.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _make_pptx_with_notes_bytes() -> bytes:
    """Create a synthetic PPTX archive with slide title, body text, table, and speaker notes."""
    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree>'
        '<p:sp><p:txBody>'
        '<a:p><a:r><a:t>ASEAN Site Setup</a:t></a:r></a:p>'
        '<a:p><a:r><a:t>Inventory Org: MY_TOL_01 mapped to BU MY_BU_01.</a:t></a:r></a:p>'
        '</p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:sld>'
    )
    notes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree><p:sp><p:txBody>'
        '<a:p><a:r><a:t>Critical note: Sales Account 401200 must be assigned to external toller customer site.</a:t></a:r></a:p>'
        '</p:txBody></p:sp></p:spTree></p:cSld></p:notes>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/slides/slide1.xml", slide_xml)
        z.writestr("ppt/notesSlides/notesSlide1.xml", notes_xml)
    return buf.getvalue()


def test_docx_extraction_preserves_headings_and_in_order_tables():
    data = _make_docx_bytes([
        ("Overview", "Delivery Challan OTC_RPT_029 prints on ship-confirm.", None),
        (
            "Field Mapping",
            "Mapping rules for Delivery Challan XML payload.",
            [
                ["Source Field", "Target Field", "Rule"],
                ["WSH_DELIVERY.ID", "CHALLAN_NO", "Prefix with DC-ASEAN-"],
                ["HZ_PARTIES.TAX_ID", "TOLLER_GST", "Mandatory; fail if null"],
            ],
        ),
        ("Exception Handling", "If TAX_ID is missing, block ship-confirm with ERR_DC_004.", None),
    ])
    res = extract_document("OTC_RPT_029_Spec.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", data)
    assert res.status == "extracted"
    assert res.extracted_chars > 100
    assert "# Overview" in res.text
    assert "# Field Mapping" in res.text
    assert "| Source Field | Target Field | Rule |" in res.text
    # Table MUST appear between Field Mapping heading and Exception Handling heading (not moved to the end!)
    pos_map = res.text.index("# Field Mapping")
    pos_tbl = res.text.index("WSH_DELIVERY.ID")
    pos_exc = res.text.index("# Exception Handling")
    assert pos_map < pos_tbl < pos_exc


def test_pptx_extraction_captures_slide_title_and_speaker_notes():
    data = _make_pptx_with_notes_bytes()
    res = extract_document("KDD_052_Tolling.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", data)
    assert res.status == "extracted"
    assert res.extracted_pages == 1
    assert "## Slide 1: ASEAN Site Setup" in res.text
    assert "MY_TOL_01" in res.text
    assert "Speaker Notes" in res.text
    assert "401200" in res.text


def test_empty_and_partial_pdf_extraction_metadata():
    blank_pdf = _make_blank_pdf_bytes(2)
    res_empty = extract_document("scanned_only.pdf", "application/pdf", blank_pdf)
    assert res_empty.status == "empty"
    assert res_empty.extracted_pages == 2
    assert res_empty.warnings

    # Simulate partial PDF: page 1 has text, page 2 is blank
    class FakePage:
        def __init__(self, txt):
            self._txt = txt

        def extract_text(self):
            return self._txt

    class FakeReader:
        def __init__(self, _bio):
            self.pages = [FakePage("Page 1 functional spec for OTC_RPT_029"), FakePage("")]

    import pypdf

    orig = pypdf.PdfReader
    pypdf.PdfReader = FakeReader  # type: ignore[misc]
    try:
        res_partial = extract_document("mixed.pdf", "application/pdf", b"%PDF-1.4 fake")
    finally:
        pypdf.PdfReader = orig  # type: ignore[misc]

    assert res_partial.status == "partial"
    assert res_partial.is_partial is True
    assert res_partial.extracted_pages == 2
    assert "## Page 1" in res_partial.text
    assert any("1 of 2" in w for w in res_partial.warnings)


def test_small_attachment_and_unsupported_and_corrupt_and_empty_and_oversized():
    files = {
        "a1": b"# Small Spec\nSet u_region default to ASEAN.\n",
        "a2": b"\x00\x01\x02\x03binary",
        "a3": b"not-a-valid-zip-docx",
        "a4": b"",
        "a5": b"huge",
    }
    raw_items = [
        {"sys_id": "a1", "file_name": "small_spec.md", "attached_to": "SCTASK1", "content_type": "text/markdown", "size_bytes": len(files["a1"])},
        {"sys_id": "a2", "file_name": "archive.bin", "attached_to": "SCTASK1", "content_type": "application/octet-stream", "size_bytes": len(files["a2"])},
        {"sys_id": "a3", "file_name": "corrupt.docx", "attached_to": "SCTASK1", "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "size_bytes": len(files["a3"])},
        {"sys_id": "a4", "file_name": "empty.txt", "attached_to": "SCTASK1", "content_type": "text/plain", "size_bytes": 0},
        {"sys_id": "a5", "file_name": "giant.pdf", "attached_to": "SCTASK1", "content_type": "application/pdf", "size_bytes": 50_000_000},
    ]
    res = process_attachments(
        raw_items,
        download_fn=lambda sid: files[sid],
        ticket_query_text="Set u_region default to ASEAN",
        max_bytes=1_000_000,
        max_total_chars=50_000,
        task_number="SCTASK1",
    )
    by_name = {a["file_name"]: a for a in res.attachments}
    assert by_name["small_spec.md"]["extraction_status"] == "extracted"
    assert by_name["small_spec.md"]["attachment_id"] == "a1"
    assert by_name["small_spec.md"]["retained_chars"] > 0
    assert by_name["archive.bin"]["extraction_status"] == "unsupported"
    assert by_name["archive.bin"]["excluded"] is True
    assert by_name["corrupt.docx"]["extraction_status"] == "failed"
    assert by_name["corrupt.docx"]["extraction_error"]
    assert by_name["empty.txt"]["extraction_status"] == "empty"
    assert by_name["giant.pdf"]["extraction_status"] == "skipped_size"
    assert res.summary["discovered"] == 5
    assert res.summary["downloaded"] == 4  # giant.pdf skipped before download
    assert res.summary["skipped_size"] == 1
    assert res.summary["unsupported"] == 1
    assert res.summary["failed"] == 1


def test_attachment_exceeding_old_40k_limit_preserves_end_of_document_evidence():
    # Build a 55,000-char document whose critical rule sits at the VERY END (past old 40,000 limit!)
    filler_sections = []
    for i in range(1, 35):
        filler_sections.append(f"## Appendix {i}\n" + ("Background historical migration notes. " * 40))
    critical_tail = (
        "## Critical Field Mapping\n"
        "| Source Field | Target Field | Rule |\n"
        "| --- | --- | --- |\n"
        "| IMCC_LOT_NUM | FUSION_SERIAL_LOT | Required for ASEAN Toller MY_TOL_01; reject with ERR_IMCC_99 if blank |\n"
    )
    big_doc = ("\n\n".join(filler_sections) + "\n\n" + critical_tail).encode("utf-8")
    assert len(big_doc) > 45_000

    res = process_attachments(
        [{"sys_id": "big1", "file_name": "ASEAN_Tolling_Spec.md", "attached_to": "SCTASK0308012", "content_type": "text/markdown", "size_bytes": len(big_doc)}],
        download_fn=lambda _: big_doc,
        ticket_query_text="ASEAN Toller MY_TOL_01 IMCC_LOT_NUM serial lot mapping",
        max_total_chars=150_000,
        task_number="SCTASK0308012",
    )
    att = res.attachments[0]
    assert att["extracted_chars"] > 45_000
    assert att["is_truncated"] is False
    assert "ERR_IMCC_99" in att["text"]
    assert "IMCC_LOT_NUM" in att["text"]


def test_strict_total_budget_and_relevance_prioritization_beats_return_order():
    # Return-order #1 is a huge irrelevant log; Return-order #2 is the critical ASEAN spec!
    irrelevant_log = ("INFO 2026-11-01 heartbeat ok ping server node-7\n" * 600).encode("utf-8")
    critical_spec = (
        "# ASEAN Delivery Challan OTC_RPT_029 Spec\n\n"
        "## Trigger Rule\n"
        "Print OTC_RPT_029 when WSH_DELIVERY_DETAILS.RELEASED_STATUS = 'C' for Org MY_TOL_01.\n\n"
        "## Error Handling\n"
        "If IMCC endpoint returns HTTP 503, retry 3 times with 60s backoff and notify MG_Fusion_P2D.\n"
    ).encode("utf-8")
    large_table_doc = (
        "# Master Data Mapping\n\n"
        "| Source | Target | Rule |\n"
        "| --- | --- | --- |\n"
        + "\n".join(f"| SRC_COL_{i} | TGT_COL_{i} | Copy value for MY_TOL_01 |" for i in range(1, 80))
    ).encode("utf-8")

    files = {"log1": irrelevant_log, "spec2": critical_spec, "map3": large_table_doc}
    raw_items = [
        {"sys_id": "log1", "file_name": "server_debug.log", "attached_to": "SCTASK1", "content_type": "text/plain", "size_bytes": len(irrelevant_log)},
        {"sys_id": "spec2", "file_name": "OTC_RPT_029_Spec.md", "attached_to": "SCTASK1", "content_type": "text/markdown", "size_bytes": len(critical_spec)},
        {"sys_id": "map3", "file_name": "ASEAN_Master_Data_Mapping.md", "attached_to": "SCTASK1", "content_type": "text/markdown", "size_bytes": len(large_table_doc)},
    ]

    budget = 3000
    res = process_attachments(
        raw_items,
        download_fn=lambda sid: files[sid],
        ticket_query_text="ASEAN Delivery Challan OTC_RPT_029 Org MY_TOL_01 IMCC Master Data Mapping",
        max_total_chars=budget,
        chunk_size=900,
        task_number="SCTASK1",
    )

    # Total retained characters MUST NEVER exceed budget
    assert res.summary["total_retained_chars"] <= budget
    # Relevant spec returned 2nd MUST be ranked above irrelevant log returned 1st!
    by_name = {a["file_name"]: a for a in res.attachments}
    assert by_name["OTC_RPT_029_Spec.md"]["relevance_score"] > by_name["server_debug.log"]["relevance_score"]
    assert "RELEASED_STATUS" in by_name["OTC_RPT_029_Spec.md"]["text"]
    assert "SRC_COL_1" in by_name["ASEAN_Master_Data_Mapping.md"]["text"]
    # Partial/excluded status must be explicitly observed, never silently reported as full
    if by_name["server_debug.log"]["retained_chars"] == 0:
        assert by_name["server_debug.log"]["excluded"] is True
        assert by_name["server_debug.log"]["exclusion_reason"]


def test_build_ticket_query_text_uses_full_description_and_variables():
    long_desc = ("Prefix context. " * 40) + "CRITICAL_END_TOKEN_IMCC_V2"
    q = build_ticket_query_text(
        task={"short_description": "ASEAN Toller Setup", "description": long_desc},
        requested_item={"short_description": "RITM Toller", "description": "Need OTC_RPT_029"},
        ritm_variables=[{"question": "Target Org", "answer": "MY_TOL_01"}],
        journal=[{"text": "Work note: verify COA 401200"}],
    )
    assert "CRITICAL_END_TOKEN_IMCC_V2" in q
    assert "OTC_RPT_029" in q
    assert "MY_TOL_01" in q
    assert "401200" in q
