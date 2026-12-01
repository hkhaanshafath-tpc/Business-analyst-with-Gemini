"""Phase 10 tests: Structure-aware chunking & multi-query hybrid Knowledge Fabric retrieval."""

import pytest

from fdd_agent import config
from fdd_agent.tools.chunking import chunk_document
from fdd_agent.tools import knowledge_fabric as kf


# ============================ CHUNKING TESTS ============================
def test_chunk_normal_paragraphs_and_headings_and_page_metadata():
    doc = (
        "# Tolling Process Spec\n\n"
        "## Page 1\n"
        "## Overview\n"
        "ASEAN external tolling mirrors the India baseline in Oracle Fusion.\n\n"
        "## Page 2\n"
        "## Integration Rules\n"
        "IMCC payload transmits serial_lot_number on ship-confirmation.\n"
    )
    chunks = chunk_document(
        doc,
        source_name="Specs/Tolling.pdf",
        source_id="att-100",
        source_type="servicenow_attachment",
        max_chunk_chars=600,
    )
    assert len(chunks) == 2
    assert chunks[0].page_number == 1
    assert chunks[0].section_heading == "Overview"
    assert chunks[0].source_name == "Specs/Tolling.pdf"
    assert chunks[0].source_id == "att-100"
    assert chunks[0].chunk_id.startswith("CHK-")
    assert chunks[1].page_number == 2
    assert chunks[1].section_heading == "Integration Rules"
    assert chunks[1].has_implementation_signals is True


def test_chunk_oversized_paragraph_enforces_limit_cleanly():
    huge_para = " ".join(
        f"Sentence {i} describes field u_toller_code validation rule for MY_TOL_01."
        for i in range(1, 60)
    )
    chunks = chunk_document(
        f"## Validation Rules\n{huge_para}",
        source_name="rules.md",
        max_chunk_chars=500,
    )
    assert len(chunks) >= 5
    for ch in chunks:
        assert len(ch.text) <= 500
        assert ch.section_heading == "Validation Rules"
        assert "## Validation Rules" in ch.text


def test_chunk_large_table_repeats_headers_and_never_tears_rows():
    header = "| Source Field | Target Field | Transformation Rule |\n| --- | --- | --- |"
    rows = [f"| SRC_FIELD_{i:02d} | TGT_FIELD_{i:02d} | Map value {i} when org is MY_TOL_01 |" for i in range(1, 45)]
    table_doc = "## Field Mapping\n" + header + "\n" + "\n".join(rows)

    chunks = chunk_document(table_doc, source_name="mapping.docx", max_chunk_chars=600)
    assert len(chunks) >= 4
    seen_rows = set()
    for ch in chunks:
        assert len(ch.text) <= 600
        assert ch.has_table is True
        # EVERY continuation chunk MUST repeat the table header so column relationships stay intact!
        assert "| Source Field | Target Field | Transformation Rule |" in ch.text
        for ln in ch.text.splitlines():
            if ln.startswith("| SRC_FIELD_"):
                assert ln.endswith("|")  # never torn mid-row
                seen_rows.add(ln)
    assert len(seen_rows) == 44


# ============================ RETRIEVAL TESTS ============================
@pytest.fixture()
def rich_kb(tmp_path, monkeypatch):
    specs = tmp_path / "Specs"
    specs.mkdir()
    (specs / "OTC_RPT_029_Delivery_Challan.md").write_text(
        "# Delivery Challan Printing OTC_RPT_029\n\n"
        "## Page 3\n"
        "## Trigger Conditions\n"
        "Delivery Challan report OTC_RPT_029 triggers automatically when shipment line status becomes Ship-Confirmed "
        "in WSH_DELIVERY_DETAILS for external tolling organizations.\n\n"
        "## Page 4\n"
        "## Field Mapping\n"
        "| Source Field | Target Field | Rule |\n"
        "| --- | --- | --- |\n"
        "| WSH_DELIVERY.DELIVERY_ID | CHALLAN_NUM | Prefix with DC- and Org Code |\n"
        "| HZ_PARTIES.TAX_REG_NUM | TOLLER_TAX_ID | Mandatory; raise ERR_DC_004 if empty |\n",
        encoding="utf-8",
    )
    (specs / "KDD_052_Tolling_Process.md").write_text(
        "# Project Odyssey KDD 052 - Tolling Process\n\n"
        "## Slide 5: Site Setup\n"
        "Configure Inventory Organization linked to Business Unit and Finance Chart of Accounts (COA) segment 401200.\n\n"
        "## Slide 9: Integrations and Alerts\n"
        "IMCC interface posts JSON shipment payload to /api/v1/imcc/tolling-dispatch. "
        "On HTTP 500/503 retry 3 times (60s backoff) and trigger e-Alert ALRT_TOL_ERR to MG_Fusion_P2D.\n",
        encoding="utf-8",
    )
    (specs / "HR_Leave_Policy.md").write_text(
        "# HR Annual Leave Policy\n\n## Carryover\nEmployees may carry over up to 5 vacation days.\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(config, "KNOWLEDGE_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "KNOWLEDGE_GCS_BUCKET", "")
    monkeypatch.setattr(config, "KNOWLEDGE_INCLUDE_SAMPLES", False)
    monkeypatch.setattr(kf, "_fabric", None)
    yield tmp_path
    monkeypatch.setattr(kf, "_fabric", None)


def test_build_retrieval_queries_targets_only_relevant_dimensions():
    simple_ticket = {
        "task": {"short_description": "Update HR leave carryover text", "description": "Change holiday carryover text on intranet."},
        "requested_item": None,
        "ritm_variables": [],
        "journal": [],
        "attachments": [],
    }
    simple_qs = kf.build_retrieval_queries(simple_ticket)
    dims = [q["dimension"] for q in simple_qs]
    assert "core_request" in dims
    assert "integration" not in dims
    assert "reporting_outputs" not in dims

    complex_ticket = {
        "task": {
            "short_description": "ASEAN Toller Process Setup",
            "description": (
                "Implement external tolling in Oracle Fusion for ASEAN. Setup Inventory Org, Business Unit, COA, "
                "Customer Master, Supplier Master, Delivery Challan OTC_RPT_029 printing, IMCC interface, GCM, "
                "and e-Alert exception handling. Include UAT scenarios."
            ),
        },
        "requested_item": {"short_description": "ASEAN Tolling", "description": "Mirror India baseline KDD 052"},
        "ritm_variables": [{"question": "Report ID", "answer": "OTC_RPT_029"}],
        "journal": [],
        "attachments": [{"file_name": "KDD_052_Tolling.pptx"}],
    }
    complex_qs = kf.build_retrieval_queries(complex_ticket, max_queries=6)
    cdims = {q["dimension"] for q in complex_qs}
    assert len(complex_qs) >= 4
    assert "core_request" in cdims
    assert "integration" in cdims
    assert "data_and_mapping" in cdims


def test_hybrid_retrieval_exact_id_expansion_dedup_and_traceability(rich_kb):
    # Query expansion: "BU COA toller" should retrieve Slide 5 ("Business Unit ... Chart of Accounts ... Tolling")
    fabric = kf.get_knowledge_fabric(reload=True)
    hits = fabric.search_chunks("BU COA toller setup", top_k=5)
    assert hits
    assert any("401200" in c.text for c, _ in hits)
    assert all("HR_Leave_Policy" not in c.rel_path for c, _ in hits)

    # Multi-query retrieval across full ticket deduplicates chunks & preserves rich provenance
    ticket = {
        "task": {
            "short_description": "ASEAN Toller Process Setup",
            "description": (
                "Configure Inventory Org, BU, COA, Delivery Challan OTC_RPT_029 printing field mapping, "
                "and IMCC interface retry exception handling."
            ),
        },
        "ritm_variables": [{"question": "Baseline", "answer": "KDD 052"}],
    }
    res = kf.retrieve_knowledge_for_ticket(ticket, top_k=8, max_chars=12000, task_number="SCTASK0308012")
    chunk_ids = [rc.chunk.chunk_id for rc in res.chunks]
    assert len(chunk_ids) == len(set(chunk_ids))  # strictly deduplicated!
    represented_docs = {rc.chunk.rel_path for rc in res.chunks}
    assert "Specs/OTC_RPT_029_Delivery_Challan.md" in represented_docs
    assert "Specs/KDD_052_Tolling_Process.md" in represented_docs
    assert "Specs/HR_Leave_Policy.md" not in represented_docs

    # Every chunk retains full traceability metadata
    for rc in res.chunks:
        meta = rc.chunk.to_metadata(score=rc.score, retrieval_query=rc.retrieval_query, dimension=rc.retrieval_dimension)
        assert meta["chunk_id"]
        assert meta["source_document"]
        assert meta["section_heading"]
        assert meta["page_number"] is not None
        assert meta["retrieval_query"]
        assert meta["retrieval_score"] > 0

    # Strict context limit enforcement
    small_res = kf.retrieve_knowledge_for_ticket(ticket, top_k=8, max_chars=1200, task_number="SCTASK0308012")
    assert len(small_res.formatted_context) <= 1800
    assert len(small_res.chunks) < len(res.chunks)
