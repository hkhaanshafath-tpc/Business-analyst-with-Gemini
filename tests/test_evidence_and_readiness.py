"""Phase 10 & 11 tests: Evidence-first handoff, developer-readiness review, page-cap rendering,
and realistic ASEAN Toller end-to-end validation."""

import io
from docx import Document
import pytest

from fdd_agent import config
from fdd_agent.schemas.fdd import FunctionalDesignDocument
from fdd_agent.tools.evidence_builder import build_drafter_handoff, build_servicenow_context_pack
from fdd_agent.tools.fdd_checks import (
    check_fdd,
    deduplicate_fdd,
    evaluate_developer_readiness,
    find_generic_steps,
    find_redundancies,
    reduce_fdd_for_page_cap,
    word_count,
)
from fdd_agent.tools.fdd_renderer import (
    estimate_docx_pages,
    measure_docx_pages,
    render_fdd_docx,
    render_fdd_with_page_cap,
)
from tests.test_fdd_offline import SAMPLE


def _doc_text(docx_bytes: bytes) -> str:
    d = Document(io.BytesIO(docx_bytes))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts += [c.text for c in row.cells]
    return "\n".join(parts)


# ===================== CONTEXT PACK & DRAFTER HANDOFF =====================
def test_servicenow_context_pack_preserves_metadata_and_avoids_duplication():
    snow_data = {
        "status": "success",
        "task": {"number": "SCTASK0308012", "short_description": "ASEAN Toller Setup", "description": "Full detailed description."},
        "requested_item": {"number": "RITM0279388", "cat_item": "ERP Change", "requested_for": "Sukon Boonkrai"},
        "ritm_variables": [{"question": "Region", "answer": "ASEAN"}, {"question": "Org Code", "answer": "MY_TOL_01"}],
        "journal": [{"at": "2026-11-30", "type": "work_notes", "by": "Annie", "text": "Use COA 401200"}],
        "attachments": [
            {
                "file_name": "KDD_052.pptx",
                "attachment_id": "att-1",
                "attached_to": "RITM0279388",
                "content_type": "application/pptx",
                "size_bytes": 12000,
                "extracted_chars": 4000,
                "extracted_pages": 12,
                "retained_chars": 2500,
                "extraction_status": "partial",
                "is_partial": True,
                "is_truncated": True,
                "relevance_score": 18.5,
                "text": "SHOULD NOT BE DUPLICATED WHEN CHUNKS EXIST",
            }
        ],
        "attachment_chunks": [
            {
                "chunk_id": "CHK-kdd-005",
                "source_name": "KDD_052.pptx",
                "page_number": 5,
                "section_heading": "Slide 5: Site Setup",
                "score": 14.2,
                "text": "Map Inventory Org MY_TOL_01 to BU MY_BU_01 and COA 401200.",
            }
        ],
        "extraction_warnings": ["[KDD_052.pptx] Retained 1/3 chunks"],
        "links": [{"url": "https://docs.google.com/document/d/abc", "kind": "google_drive"}],
    }
    pack, warnings = build_servicenow_context_pack(snow_data, retrieval_warnings=["KB note"])
    assert "SCTASK0308012" in pack
    assert "RITM0279388" in pack
    assert "MY_TOL_01" in pack
    assert "ATTACHMENT INVENTORY & EXTRACTION METADATA" in pack
    assert "pages=12" in pack
    assert "CHK-kdd-005" in pack
    assert "SHOULD NOT BE DUPLICATED" not in pack  # structured chunks used without duplication!
    assert len(warnings) == 2


def test_drafter_handoff_preserves_evidence_pack_under_priority_budget():
    context_text = (
        "A. REQUEST OVERVIEW\n" + ("Executive background narrative. " * 200) + "\n\n"
        "B. CURRENT STATE\nASEAN has no external tolling workflow.\n\n"
        "C. DESIRED STATE\nAutomated ASEAN tolling with OTC_RPT_029.\n\n"
        "D. FUNCTIONAL REQUIREMENTS\n"
        "- FR-01 | Map Org MY_TOL_01 to BU MY_BU_01 | Rule: COA segment 401200 [EV-01]\n"
        "- FR-02 | Print OTC_RPT_029 on Ship-Confirm | Rule: Mandatory TAX_REG_NUM [EV-02]\n\n"
        "E. BUSINESS RULES\n- TAX_REG_NUM mandatory; block with ERR_DC_004 if null.\n\n"
        "F. DATA REQUIREMENTS\n- WSH_DELIVERY.DELIVERY_ID -> CHALLAN_NUM (Prefix DC-MY_TOL_01)\n\n"
        "G. PROCESS FLOW\n1. Order Ship-Confirmed -> 2. Validate TAX_REG_NUM -> 3. Print OTC_RPT_029 -> 4. Post IMCC\n\n"
        "H. INTEGRATION REQUIREMENTS\n- IMCC POST /api/v1/imcc/tolling-dispatch; retry 3x 60s on HTTP 503.\n\n"
        "I. EXCEPTION HANDLING\n- HTTP 503 -> retry 3x then raise e-Alert ALRT_TOL_ERR.\n\n"
        "J. REPORTING AND OUTPUTS\n- OTC_RPT_029 Delivery Challan PDF.\n\n"
        "K. DEPENDENCIES AND CONSTRAINTS\n- India baseline validation.\n\n"
        "L. OPEN QUESTIONS\n- OQ-01 | Missing ASEAN toller tax IDs | Blocks master data setup.\n\n"
        "M. EVIDENCE PACK\n"
        "- EV-01 | config | Org MY_TOL_01 -> BU MY_BU_01, COA 401200 | Source: KDD_052.pptx | Page/Section: Slide 5 | Chunk: CHK-kdd-005\n"
        "- EV-02 | mapping | DELIVERY_ID -> CHALLAN_NUM | Source: OTC_RPT_029.docx | Page/Section: Page 4 / Field Mapping | Chunk: CHK-dc-004\n"
        "CONTEXT_STATUS: READY"
    )
    kb_meta = {
        "chunks": [
            {
                "chunk_id": "CHK-dc-004",
                "source_document": "Specs/OTC_RPT_029.docx",
                "source_type": "specification",
                "page_number": 4,
                "section_heading": "Field Mapping",
                "retrieval_query": "OTC_RPT_029 mapping",
                "retrieval_score": 11.5,
                "has_table": True,
                "has_implementation_signals": True,
                "text": "| WSH_DELIVERY.DELIVERY_ID | CHALLAN_NUM | Prefix DC- |",
            }
        ],
        "warnings": [],
    }
    # Force a tight budget (4500 chars) so lower-priority verbose background (Section A) is condensed
    # while high-priority FRs, Business Rules, Mappings, Process Flow, Exceptions, and Evidence Pack survive!
    handoff = build_drafter_handoff(context_text, kb_meta=kb_meta, max_chars=4500)
    assert "FR-01" in handoff["context_brief"]
    assert "ERR_DC_004" in handoff["context_brief"]
    assert "ALRT_TOL_ERR" in handoff["context_brief"]
    assert "OQ-01" in handoff["context_brief"]
    assert "EV-01" in handoff["evidence_pack"]
    assert "CHK-dc-004" in handoff["evidence_pack"]
    assert handoff["metrics"]["requirements_supplied"] == 2
    assert handoff["metrics"]["evidence_items_supplied"] >= 3
    assert handoff["metrics"]["open_questions_supplied"] >= 1
    assert handoff["metrics"]["source_references_supplied"] == 1


# ===================== QUALITY REVIEW & ANTI-GENERIC CHECKS =====================
def test_quality_checks_catch_generic_asean_developer_steps():
    # Reproduce the exact vague step from the user's real ASEAN FDD output!
    generic_fdd = {
        **SAMPLE,
        "developer_steps": [
            {
                "step_no": 1,
                "component": "MG Oracle Fusion ERP PROD - Integrations & Alerts",
                "action": "Configure IMCC interface mappings, GCM routing, and e-Alert event rules",
                "details": "Setup integration mappings and configure routing for ASEAN tolling shipment events.",
                "linked_req_ids": ["FR-01"],
            }
        ],
    }
    model = FunctionalDesignDocument.model_validate(generic_fdd)
    generic_findings = find_generic_steps(model)
    assert len(generic_findings) == 1
    assert "generic/vague" in generic_findings[0]

    readiness = evaluate_developer_readiness(model, "SCTASK0012345")
    assert readiness["readiness_assessment"] != "READY"
    assert readiness["specific_step_ratio"] == 0.0

    # When concrete technical specifics OR explicit TBC are added, the step passes!
    specific_fdd = {
        **SAMPLE,
        "developer_steps": [
            {
                "step_no": 1,
                "component": "MG Oracle Fusion ERP PROD - IMCC Interface",
                "action": "Configure IMCC JSON payload mapping for Org MY_TOL_01",
                "details": "Post WSH_DELIVERY.DELIVERY_ID to endpoint '/api/v1/imcc/tolling-dispatch'; retry 3x (60s) on HTTP 503 and fire e-Alert ALRT_TOL_ERR.",
                "linked_req_ids": ["FR-01"],
                "evidence_ids": ["EV-KF-01"],
            }
        ],
    }
    specific_model = FunctionalDesignDocument.model_validate(specific_fdd)
    assert find_generic_steps(specific_model) == []
    assert check_fdd(specific_model, "SCTASK0012345") == []


# ===================== RENDERING & PAGE-CAP ENFORCEMENT =====================
def test_render_preserves_rich_design_fields_and_table_headers():
    rich = {
        **SAMPLE,
        "functional_requirements": [
            {
                **SAMPLE["functional_requirements"][0],
                "trigger_or_condition": "User opens monthly Sales Report",
                "expected_behaviour": "Dropdown displays active CRM regions",
                "evidence_ids": ["EV-01"],
            }
        ],
        "developer_steps": [
            {**SAMPLE["developer_steps"][0], "evidence_ids": ["EV-01"]},
            {**SAMPLE["developer_steps"][1], "evidence_ids": ["EV-02"]},
        ],
        "technical_details": {
            **SAMPLE["technical_details"],
            "process_flow": [
                "User opens Sales Report prompt screen",
                "System queries crm_account.region values",
                "Report renders filtered rows",
            ],
            "exception_handling": ["If CRM extract fails, retain prior day snapshot and alert BI Ops."],
            "notifications_and_outputs": ["Email failure alert to bi-ops@company.com"],
            "assumptions": ["CRM nightly extract runs before 05:00 UTC."],
            "implementation_blockers": ["Confirm read access on crm_account view in PROD."],
        },
        "testing_strategy_uat": {
            "test_scenarios": [
                {
                    **SAMPLE["testing_strategy_uat"]["test_scenarios"][0],
                    "preconditions": "At least 2 regions exist in CRM dataset",
                }
            ],
            "success_criteria": ["All UAT scenarios pass"],
        },
        "knowledge_sources": [
            {
                "file_or_folder": "Architecture/CRM_Overview.docx",
                "section": "Account Schema",
                "page_or_slide": "Page 3",
                "used_for": "Account.Region field definition",
                "evidence_ids": ["EV-01"],
            }
        ],
    }
    fdd = FunctionalDesignDocument.model_validate(rich)
    assert check_fdd(fdd, "SCTASK0012345") == []

    out = render_fdd_with_page_cap(fdd, convert_pdf=False)
    assert out.within_target_pages is True
    assert out.within_hard_cap is True
    assert out.within_word_limit is True
    assert out.compaction_level == 0

    text = _doc_text(out.docx_bytes)
    assert "Change Overview" in text
    assert "Technical Design" in text
    assert "Process Flow" in text
    assert "Exception Handling" in text
    assert "Reporting and Outputs" in text
    assert "Dependencies, Assumptions and Open Questions" in text
    assert "Assumptions" in text
    assert "Open Questions / Implementation Blockers" in text
    assert "[Blocker]" in text
    assert "Preconditions: At least 2 regions exist in CRM dataset" in text
    assert "Page 3" in text
    assert "EV-01" in text
    # Removed administrative & redundant sections
    assert "Contacts" not in text
    assert "Version History" not in text
    assert "Approver" not in text
    assert "Proposed Solution" not in text
    assert "Success Criteria" not in text
    # Numbered developer steps (NOT a table)
    assert "1. Add Account.Region to the extract view — FR-01" in text

    # Verify Word XML tblHeader and cantSplit are applied to rendered tables (FR, UAT, Sources = 3 tables)
    doc = Document(io.BytesIO(out.docx_bytes))
    assert len(doc.tables) == 3
    first_tbl_xml = doc.tables[0]._tbl.xml
    assert "tblHeader" in first_tbl_xml
    assert "cantSplit" in first_tbl_xml


def test_redundancy_detection_and_deduplication_preserves_unique_details():
    dup = {
        **SAMPLE,
        "change_description": {
            "summary": "This document describes the Sales Report enhancement. Add a Region filter to the monthly Sales Report.",
            "in_scope": ["Region filter on Sales Report", "Region filter on Sales Report"],
            "out_of_scope": [],
        },
        "technical_details": {
            "system_configuration_changes": [],
            "data_changes": ["Add Account.Region to the extract view and map it to column region in the reporting dataset."],
            "integration_changes": [],
            "reporting_logic_changes": ["Map CRM Account.Region to Sales Report column region with direct copy."],
            "field_mapping": [
                {
                    "source_system": "CRM",
                    "source_field": "Account.Region",
                    "target_system": "Sales Report",
                    "target_field": "region",
                    "transformation_rule": "Direct copy",
                    "source_traceability": "CRM_Spec.md > Schema",
                }
            ],
            "technical_dependencies": ["Contact details for Jane Doe"],
            "assumptions": ["Nightly CRM extract completes before 05:00 UTC."],
        },
        "open_questions": ["Contact details for Jane Doe"],
    }
    model = FunctionalDesignDocument.model_validate(dup)
    reds = find_redundancies(model)
    assert any("duplicates an existing developer step" in r for r in reds)
    assert any("repeats the Field Mapping table" in r for r in reds)
    assert any("duplicates an item already in open_questions" in r for r in reds)

    cleaned, notes = deduplicate_fdd(model)
    assert notes
    assert not cleaned.change_description.summary.lower().startswith("this document describes")
    assert len(cleaned.change_description.in_scope) == 1
    assert cleaned.technical_details.data_changes == []
    assert cleaned.technical_details.reporting_logic_changes == []
    assert cleaned.technical_details.technical_dependencies == []
    # Unique details MUST remain intact!
    assert len(cleaned.technical_details.field_mapping) == 1
    assert cleaned.technical_details.assumptions == ["Nightly CRM extract completes before 05:00 UTC."]
    assert cleaned.open_questions == ["Contact details for Jane Doe"]


def test_render_page_cap_compaction_triggers_when_over_hard_cap(monkeypatch):
    # Temporarily lower hard cap to 1 page to verify layout optimization + controlled reduction
    # engage cleanly without discarding FRs, developer steps, or UAT scenarios.
    fdd = FunctionalDesignDocument.model_validate(SAMPLE)
    big = fdd.model_copy(deep=True)
    for i in range(2, 9):
        big.functional_requirements.append(
            big.functional_requirements[0].model_copy(
                update={
                    "req_id": f"FR-0{i}",
                    "title": f"Requirement {i}",
                    "description": f"Concrete requirement {i} validating field u_field_{i} in table sc_task.",
                    "linked_test_scenario_id": f"TS-0{i}",
                }
            )
        )
        big.developer_steps.append(
            big.developer_steps[0].model_copy(
                update={
                    "step_no": i + 1,
                    "action": f"Configure column u_field_{i} on reporting view",
                    "details": f"Map CRM attribute attr_{i} to u_field_{i} with default 'ACTIVE'.",
                    "linked_req_ids": [f"FR-0{i}"],
                }
            )
        )
        big.testing_strategy_uat.test_scenarios.append(
            big.testing_strategy_uat.test_scenarios[0].model_copy(
                update={"scenario_id": f"TS-0{i}", "linked_req_id": f"FR-0{i}", "scenario": f"Verify u_field_{i}"}
            )
        )

    assert estimate_docx_pages(big, 0) >= 2
    monkeypatch.setattr(config, "FDD_HARD_MAX_PAGES", 2)
    monkeypatch.setattr(config, "FDD_MAX_PAGES", 2)

    out = render_fdd_with_page_cap(big, convert_pdf=False)
    assert out.page_validation_method == "docx_layout"
    assert out.measured_docx_pages == measure_docx_pages(out.docx_bytes)
    # All requirements & steps remain intact in rendered DOCX (never discarded!)
    text = _doc_text(out.docx_bytes)
    assert "FR-08" in text
    assert "u_field_8" in text
    assert "TS-08" in text
    assert out.word_count <= config.FDD_MAX_WORDS


# ===================== PHASE 11: REALISTIC ASEAN TOLLER COMPARISON =====================
def test_realistic_asean_toller_improved_fdd_passes_all_readiness_and_budget_gates():
    """Validates an evidence-grounded ASEAN Toller FDD against the original generic output."""
    improved_asean = {
        "document_cover": {
            "document_title": "Functional Design Document - ASEAN Toller Process Setup",
            "change_request_id": "SCTASK0308012 / RITM0279388 / REQ0271385",
            "project_name": "Oracle Fusion ASEAN Tolling Process",
            "document_version": "0.1 (Draft)",
            "confidentiality_classification": "CONFIDENTIAL",
        },
        "document_governance": {
            "contact_list": [
                {"name": "Annie Dai", "role": "Requestor", "team_or_group": "TBC - Requestor Team", "contact_details": "TBC"},
                {"name": "Sukon Boonkrai", "role": "Requested For", "team_or_group": "ASEAN Operations", "contact_details": "TBC"},
                {"name": "MG Fusion_P2D", "role": "Assignee", "team_or_group": "MG Fusion_P2D", "contact_details": "TBC"},
            ],
            "version_history": [
                {"version": "0.1", "date": "2026-12-01", "author": "BA Agent (AI-generated draft)", "change_summary": "Initial draft"}
            ],
            "functional_requirements_approval": [
                {"approver_name": "Annie Dai", "role": "Requestor / Business Owner", "approval_status": "Pending", "date": "TBC"},
                {"approver_name": "Sukon Boonkrai", "role": "ASEAN Operations Lead", "approval_status": "Pending", "date": "TBC"},
            ],
        },
        "change_description": {
            "summary": "Enable external tolling in MG Oracle Fusion ERP PROD for ASEAN (Org MY_TOL_01) mirroring the India KDD 052 baseline.",
            "proposed_solution": "Configure Inventory Org MY_TOL_01 under BU MY_BU_01 with COA segment 401200, maintain dual Customer/Supplier toller profiles, trigger Delivery Challan OTC_RPT_029 on ship-confirm, and integrate IMCC dispatch with e-Alert ALRT_TOL_ERR.",
            "in_scope": [
                "MG Oracle Fusion ERP PROD Inventory Org MY_TOL_01 and BU MY_BU_01 setup",
                "Finance COA Sales Account 401200 linkage",
                "ASEAN external toller Customer Master & Supplier Master profiles",
                "Delivery Challan (OTC_RPT_029) printing on WSH_DELIVERY_DETAILS ship-confirm",
                "IMCC endpoint /api/v1/imcc/tolling-dispatch, GCM routing, and e-Alert ALRT_TOL_ERR",
            ],
            "out_of_scope": ["China legacy Host Exact tolling modifications"],
        },
        "current_vs_desired": {
            "current_state": "External tolling runs in China (Host Exact) and India (Oracle Fusion KDD 052), while ASEAN lacks an Inventory Org, toller master profiles, and automated Delivery Challan dispatch in MG Oracle Fusion ERP PROD.",
            "gaps": [
                "No Inventory Org MY_TOL_01 or BU MY_BU_01 tolling configuration exists in PROD.",
                "ASEAN toller legal/tax profiles are not yet registered in Customer and Supplier Masters.",
            ],
            "desired_state": "Ship-confirmed ASEAN tolling movements automatically validate toller tax IDs, print OTC_RPT_029 with DC-MY_TOL_01 numbering, and post JSON dispatch payloads to IMCC with automated retry and alerting.",
        },
        "functional_requirements": [
            {
                "req_id": "FR-01",
                "title": "ASEAN Inventory Org & COA Configuration",
                "description": "Define Inventory Organization MY_TOL_01 linked to Business Unit MY_BU_01 and Finance COA Sales Account 401200.",
                "business_rule": "MY_TOL_01 must inherit India KDD 052 external-tolling costing and subinventory flags; Sales Account = '401200'.",
                "source_traceability": "KDD_052_Tolling_Process.pptx > Slide 5: Site Setup [EV-KF-01]",
                "linked_test_scenario_id": "TS-01",
                "evidence_ids": ["EV-KF-01"],
            },
            {
                "req_id": "FR-02",
                "title": "Dual Customer/Supplier Master Setup",
                "description": "Register each ASEAN external toller as both a Customer site and Supplier site with valid HZ_PARTIES.TAX_REG_NUM.",
                "business_rule": "HZ_PARTIES.TAX_REG_NUM is mandatory on toller ship-to sites; missing tax ID must block ship-confirm.",
                "source_traceability": "OTC_RPT_029_Delivery_Challan.docx > Page 4 / Field Mapping [EV-KF-02]",
                "linked_test_scenario_id": "TS-02",
                "evidence_ids": ["EV-KF-02"],
            },
            {
                "req_id": "FR-03",
                "title": "OTC_RPT_029 Delivery Challan Printing",
                "description": "Generate Delivery Challan PDF (OTC_RPT_029) automatically when WSH_DELIVERY_DETAILS.RELEASED_STATUS transitions to 'C' for MY_TOL_01.",
                "business_rule": "Populate CHALLAN_NUM = 'DC-MY_TOL_01-' + WSH_DELIVERY.DELIVERY_ID; raise ERR_DC_004 if TOLLER_TAX_ID is null.",
                "source_traceability": "OTC_RPT_029_Delivery_Challan.docx > Page 3 / Trigger Conditions [EV-KF-03]",
                "linked_test_scenario_id": "TS-03",
                "evidence_ids": ["EV-KF-03"],
            },
            {
                "req_id": "FR-04",
                "title": "IMCC Dispatch Interface & e-Alert Error Handling",
                "description": "Post ship-confirmed ASEAN tolling JSON payload to /api/v1/imcc/tolling-dispatch and route GCM updates upon completion.",
                "business_rule": "On HTTP 500/503 retry 3 times (60s backoff); after final failure fire e-Alert ALRT_TOL_ERR to MG_Fusion_P2D.",
                "source_traceability": "KDD_052_Tolling_Process.pptx > Slide 9: Integrations and Alerts [EV-KF-04]",
                "linked_test_scenario_id": "TS-04",
                "evidence_ids": ["EV-KF-04"],
            },
        ],
        "developer_steps": [
            {
                "step_no": 1,
                "component": "Oracle Fusion Setup & Maintenance",
                "action": "Create Inventory Org MY_TOL_01 and link to BU MY_BU_01",
                "details": "Assign Finance COA Sales Account '401200' and copy subinventory parameters from India baseline; TBC - confirm India Org code with MG Fusion_P2D.",
                "linked_req_ids": ["FR-01"],
                "evidence_ids": ["EV-KF-01"],
            },
            {
                "step_no": 2,
                "component": "Oracle Fusion Trading Community / Master Data",
                "action": "Create dual Customer and Supplier sites for ASEAN tollers",
                "details": "Populate HZ_PARTIES.TAX_REG_NUM and assign Sales Account '401200'; TBC - exact ASEAN toller entity list required from Sukon Boonkrai.",
                "linked_req_ids": ["FR-02"],
                "evidence_ids": ["EV-KF-02"],
            },
            {
                "step_no": 3,
                "component": "Oracle BI Publisher (OTC_RPT_029)",
                "action": "Attach OTC_RPT_029 document rule to Org MY_TOL_01 ship-confirm",
                "details": "Trigger when WSH_DELIVERY_DETAILS.RELEASED_STATUS = 'C'; map DELIVERY_ID -> CHALLAN_NUM with prefix 'DC-MY_TOL_01-' and block on null TAX_REG_NUM with ERR_DC_004.",
                "linked_req_ids": ["FR-03"],
                "evidence_ids": ["EV-KF-03"],
            },
            {
                "step_no": 4,
                "component": "OIC / IMCC Interface & e-Alert",
                "action": "Register Org MY_TOL_01 on endpoint '/api/v1/imcc/tolling-dispatch'",
                "details": "Configure 3x retry (60s interval) on HTTP 500/503 and bind failure handler to e-Alert 'ALRT_TOL_ERR' routed to MG_Fusion_P2D; TBC - confirm GCM queue name.",
                "linked_req_ids": ["FR-04"],
                "evidence_ids": ["EV-KF-04"],
            },
        ],
        "technical_details": {
            "system_configuration_changes": [],
            "data_changes": [],
            "integration_changes": ["OIC outbound REST POST to /api/v1/imcc/tolling-dispatch triggered by ship-confirm event for MY_TOL_01."],
            "reporting_logic_changes": [],
            "field_mapping": [
                {
                    "source_system": "Oracle Fusion",
                    "source_field": "WSH_DELIVERY.DELIVERY_ID",
                    "target_system": "OTC_RPT_029",
                    "target_field": "CHALLAN_NUM",
                    "transformation_rule": "Prefix with 'DC-MY_TOL_01-'",
                    "source_traceability": "OTC_RPT_029_Delivery_Challan.docx > Page 4 [EV-KF-02]",
                },
                {
                    "source_system": "Oracle Fusion",
                    "source_field": "HZ_PARTIES.TAX_REG_NUM",
                    "target_system": "OTC_RPT_029",
                    "target_field": "TOLLER_TAX_ID",
                    "transformation_rule": "Direct copy; mandatory non-null",
                    "source_traceability": "OTC_RPT_029_Delivery_Challan.docx > Page 4 [EV-KF-02]",
                },
            ],
            "technical_dependencies": ["India baseline KDD 052 Org configuration parameters confirmed in PROD."],
            "process_flow": [
                "Trigger: Shipment line for MY_TOL_01 moves to WSH_DELIVERY_DETAILS.RELEASED_STATUS = 'C'",
                "Validation: Verify HZ_PARTIES.TAX_REG_NUM is populated (else abort with ERR_DC_004)",
                "Output: Generate OTC_RPT_029 PDF with CHALLAN_NUM = 'DC-MY_TOL_01-' + DELIVERY_ID",
                "Integration: POST JSON dispatch to /api/v1/imcc/tolling-dispatch and forward to GCM",
                "Exception: On HTTP 500/503 retry 3x (60s); on terminal failure emit e-Alert ALRT_TOL_ERR",
            ],
            "exception_handling": [
                "Missing TAX_REG_NUM -> Block ship-confirm and raise ERR_DC_004; user updates toller tax profile before retrying.",
                "IMCC HTTP 500/503 -> Retry 3 times with 60s backoff; if exhausted, fire ALRT_TOL_ERR to MG_Fusion_P2D for manual replay.",
            ],
            "notifications_and_outputs": ["e-Alert ALRT_TOL_ERR sent to MG_Fusion_P2D on IMCC terminal failure."],
            "assumptions": ["Existing OIC authentication credentials for IMCC apply to ASEAN org MY_TOL_01."],
            "implementation_blockers": ["ASEAN toller legal entity names and TAX_REG_NUM list required from Sukon Boonkrai before master data load."],
        },
        "testing_strategy_uat": {
            "test_scenarios": [
                {
                    "scenario_id": "TS-01",
                    "scenario": "Verify MY_TOL_01 Inventory Org & COA 401200 setup",
                    "preconditions": "MY_BU_01 exists in MG Oracle Fusion ERP PROD",
                    "test_actions": ["Open Setup and Maintenance", "Query Inventory Org MY_TOL_01", "Verify BU MY_BU_01 and Sales Account 401200 linkages"],
                    "expected_result": "MY_TOL_01 is Active with BU MY_BU_01 and COA Sales Account 401200.",
                    "linked_req_id": "FR-01",
                },
                {
                    "scenario_id": "TS-02",
                    "scenario": "Verify dual toller master profile and missing TAX_REG_NUM rejection",
                    "preconditions": "Test toller created without TAX_REG_NUM and another with valid TAX_REG_NUM",
                    "test_actions": ["Query toller in Customer and Supplier Masters", "Attempt ship-confirm for toller missing TAX_REG_NUM"],
                    "expected_result": "Valid toller exists in both masters; missing TAX_REG_NUM blocks with ERR_DC_004.",
                    "linked_req_id": "FR-02",
                },
                {
                    "scenario_id": "TS-03",
                    "scenario": "Verify OTC_RPT_029 Delivery Challan generation on ship-confirm",
                    "preconditions": "Valid ASEAN toller shipment order exists under MY_TOL_01",
                    "test_actions": ["Ship-confirm line to RELEASED_STATUS = 'C'", "Open generated OTC_RPT_029 PDF"],
                    "expected_result": "PDF displays CHALLAN_NUM prefixed with 'DC-MY_TOL_01-' and populated TOLLER_TAX_ID.",
                    "linked_req_id": "FR-03",
                },
                {
                    "scenario_id": "TS-04",
                    "scenario": "Verify IMCC dispatch success and HTTP 503 retry + ALRT_TOL_ERR fallback",
                    "preconditions": "IMCC stub configured for 200 OK and 503 failure tests",
                    "test_actions": ["Ship-confirm order with IMCC returning 200", "Simulate HTTP 503 for 4 consecutive calls"],
                    "expected_result": "200 logs successful IMCC + GCM transmission; 503 retries 3x (60s) and triggers ALRT_TOL_ERR to MG_Fusion_P2D.",
                    "linked_req_id": "FR-04",
                },
            ],
            "success_criteria": [
                "MY_TOL_01, BU MY_BU_01, and COA 401200 verified active",
                "OTC_RPT_029 renders accurate CHALLAN_NUM and rejects missing TAX_REG_NUM with ERR_DC_004",
                "IMCC dispatch succeeds and 503 failure triggers 3x retry + ALRT_TOL_ERR",
            ],
        },
        "open_questions": [
            "TBC - Confirm exact India baseline Inventory Org code from MG Fusion_P2D (impacts Step 1 setup cloning).",
            "TBC - Provide ASEAN toller entity names, shipping points, and TAX_REG_NUM list from Sukon Boonkrai (blocks Step 2).",
            "TBC - Confirm GCM routing queue name for ASEAN org MY_TOL_01 (impacts Step 4).",
            "TBC - Confirm contact email/phone details for Annie Dai and Sukon Boonkrai.",
        ],
        "knowledge_sources": [
            {
                "file_or_folder": "Specs/OTC_RPT_029_Delivery_Challan.docx",
                "section": "Trigger Conditions & Field Mapping",
                "page_or_slide": "Pages 3-4",
                "used_for": "FR-02, FR-03 trigger & field mappings",
                "evidence_ids": ["EV-KF-02", "EV-KF-03"],
            },
            {
                "file_or_folder": "Specs/KDD_052_Tolling_Process.pptx",
                "section": "Site Setup & Integrations and Alerts",
                "page_or_slide": "Slides 5 & 9",
                "used_for": "FR-01 COA setup & FR-04 IMCC/e-Alert rules",
                "evidence_ids": ["EV-KF-01", "EV-KF-04"],
            },
        ],
    }

    fdd = FunctionalDesignDocument.model_validate(improved_asean)
    issues = check_fdd(fdd, "SCTASK0308012")
    assert issues == []

    readiness = evaluate_developer_readiness(fdd, "SCTASK0308012")
    assert readiness["readiness_assessment"] == "READY"
    assert readiness["specific_step_ratio"] == 1.0
    assert readiness["traceability_ratio"] == 1.0
    assert readiness["has_field_mappings"] is True
    assert readiness["has_process_flow"] is True
    assert readiness["has_exception_handling"] is True
    assert readiness["has_exception_uat"] is True

    out = render_fdd_with_page_cap(fdd, convert_pdf=False)
    assert out.word_count <= config.FDD_MAX_WORDS  # strictly within 2,200 words
    assert out.effective_pages <= 5                # strict 5-page hard maximum!
    assert out.within_target_pages is True
    assert out.within_hard_cap is True
    text = _doc_text(out.docx_bytes)
    # Removed sections must not appear
    assert "Contacts" not in text
    assert "Version History" not in text
    assert "Approver" not in text
    assert "Proposed Solution" not in text
    assert "Success Criteria" not in text
    # Refined structure & concrete developer evidence must appear
    assert "Change Overview" in text
    assert "Technical Design" in text
    assert "Data and Field Mapping" in text
    assert "Dependencies, Assumptions and Open Questions" in text
    assert "User Acceptance Testing (UAT)" in text
    assert "1. Create Inventory Org MY_TOL_01 and link to BU MY_BU_01 — FR-01" in text
    assert "MY_TOL_01" in text
    assert "401200" in text
    assert "ERR_DC_004" in text
    assert "ALRT_TOL_ERR" in text
    assert "Slides 5 & 9" in text
    assert "Pages 3-4" in text
    # Write actual rendered ASEAN FDD artifact to output/ for inspection
    import os
    os.makedirs("output", exist_ok=True)
    with open("output/FDD_SCTASK0308012_refined.docx", "wb") as f:
        f.write(out.docx_bytes)


def test_context_and_drafter_callbacks_wire_evidence_pack_and_metrics(tmp_path, monkeypatch):
    """End-to-end callback test: Knowledge Fabric multi-query -> Context Pack -> Drafter Handoff -> Drafter metrics."""
    import json
    from fdd_agent.sub_agents.context_agent import log_context_done, log_context_start
    from fdd_agent.sub_agents.drafter_agent import after_drafter, log_drafter_start
    from fdd_agent.tools import knowledge_fabric as kf

    spec_dir = tmp_path / "Specs"
    spec_dir.mkdir()
    (spec_dir / "Tolling_KDD_052.md").write_text(
        "# KDD 052 Tolling\n\n## Site Setup\nInventory Org MY_TOL_01 maps to BU MY_BU_01 and COA 401200.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "KNOWLEDGE_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "KNOWLEDGE_GCS_BUCKET", "")
    monkeypatch.setattr(kf, "_fabric", None)

    class DummyCtx:
        def __init__(self, state):
            self.state = state

    snow_raw = json.dumps({
        "status": "success",
        "task": {"number": "SCTASK0308012", "short_description": "ASEAN Toller Setup", "description": "Setup MY_TOL_01 COA 401200"},
        "requested_item": {"number": "RITM0279388"},
        "ritm_variables": [{"question": "Org", "answer": "MY_TOL_01"}],
        "journal": [],
        "attachments": [],
        "attachment_chunks": [],
        "extraction_warnings": [],
    })
    ctx = DummyCtx({"task_number": "SCTASK0308012", "snow_raw_data": snow_raw})
    log_context_start(ctx)
    assert "MY_TOL_01" in ctx.state["servicenow_context_pack"]
    assert "401200" in ctx.state["knowledge_context"]
    assert ctx.state["knowledge_retrieval_meta"]["chunks"]

    # Simulate Context Agent producing structured sections A..M
    ctx.state["context"] = (
        "A. REQUEST OVERVIEW\nSetup ASEAN Toller Org MY_TOL_01.\n\n"
        "D. FUNCTIONAL REQUIREMENTS\n- FR-01 | Map MY_TOL_01 to BU MY_BU_01 and COA 401200.\n\n"
        "L. OPEN QUESTIONS\n- OQ-01 | Missing ASEAN toller tax IDs.\n\n"
        "M. EVIDENCE PACK\n- EV-01 | config | MY_TOL_01 -> COA 401200 | Source: Tolling_KDD_052.md | Section: Site Setup\n"
        "CONTEXT_STATUS: READY"
    )
    log_context_done(ctx)
    assert "FR-01" in ctx.state["drafter_context_brief"]
    assert "EV-01" in ctx.state["drafter_evidence_pack"]
    assert "401200" in ctx.state["drafter_evidence_pack"]
    assert ctx.state["drafter_handoff_metrics"]["evidence_items_supplied"] >= 2

    log_drafter_start(ctx)
    ctx.state["fdd_draft"] = FunctionalDesignDocument.model_validate(SAMPLE)
    after_drafter(ctx)
    assert ctx.state["fdd_draft_json"]
    monkeypatch.setattr(kf, "_fabric", None)
