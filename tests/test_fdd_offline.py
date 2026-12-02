"""Offline tests: schema -> checks -> DOCX rendering (no ServiceNow / Gemini needed).

Run from ba_agent/:  python -m pytest -q
A sample DOCX is written to output/sample_fdd.docx so the BA can review the layout.
"""

import io
import os

from docx import Document

from fdd_agent.schemas.fdd import FunctionalDesignDocument
from fdd_agent.tools.fdd_checks import check_fdd, word_count
from fdd_agent.tools.fdd_renderer import render_fdd_docx

SAMPLE = {
    "document_cover": {
        "document_title": "Functional Design Document - Add Region filter to Sales Report",
        "change_request_id": "SCTASK0012345 / RITM0011111",
        "project_name": "Sales Reporting Enhancements",
        "document_version": "0.1 (Draft)",
        "confidentiality_classification": "CONFIDENTIAL",
    },
    "document_governance": {
        "contact_list": [{"name": "Jane Doe", "role": "Requestor", "team_or_group": "Sales Ops",
                          "contact_details": "TBC"}],
        "version_history": [{"version": "0.1", "date": "2026-11-02", "author": "BA Agent (AI-generated draft)",
                             "change_summary": "Initial draft"}],
        "functional_requirements_approval": [{"approver_name": "Jane Doe", "role": "Business Owner",
                                              "approval_status": "Pending", "date": "TBC"}],
    },
    "change_description": {
        "summary": "Add a Region filter to the monthly Sales Report.",
        "proposed_solution": "Introduce a Region prompt sourced from the CRM account region.",
        "in_scope": ["Region filter on Sales Report", "CRM extract field"],
        "out_of_scope": [],
    },
    "current_vs_desired": {
        "current_state": "Users export the report and filter manually in Excel.",
        "gaps": ["Manual filtering is slow and error-prone"],
        "desired_state": "Regional managers filter inside the report and see only their region.",
    },
    "functional_requirements": [
        {
            "req_id": "FR-01",
            "title": "Region prompt filter",
            "description": "Sales Report provides a dropdown prompt to filter records by account region.",
            "business_rule": "Values populate from CRM Account.Region. Default is 'All regions'.",
            "source_traceability": "SCTASK0012345 Description: 'Need region dropdown on monthly sales report'",
            "linked_test_scenario_id": "TS-01",
        }
    ],
    "developer_steps": [
        {"step_no": 1, "component": "CRM nightly extract",
         "action": "Add Account.Region to the extract view", "details": "Map it to column region in the reporting dataset.",
         "linked_req_ids": ["FR-01"]},
        {"step_no": 2, "component": "Sales Report",
         "action": "Add a Region prompt bound to the region column", "details": "Default value is 'All regions'.",
         "linked_req_ids": ["FR-01"]},
    ],
    "technical_details": {
        "system_configuration_changes": [],
        "data_changes": [],
        "integration_changes": [],
        "reporting_logic_changes": [],
        "field_mapping": [],
        "technical_dependencies": ["CRM extract change deployed before report change"],
    },
    "testing_strategy_uat": {
        "test_scenarios": [
            {
                "scenario_id": "TS-01",
                "scenario": "Filter Sales Report by region",
                "test_actions": ["Open Sales Report", "Select Region = EMEA", "Run report"],
                "expected_result": "Only EMEA rows are shown",
                "linked_req_id": "FR-01",
            }
        ],
        "success_criteria": ["All UAT scenarios pass"],
    },
    "open_questions": ["Contact details for Jane Doe"],
    "knowledge_sources": [],
}


def _model(data=SAMPLE):
    return FunctionalDesignDocument.model_validate(data)


def _doc_text(docx_bytes: bytes) -> str:
    d = Document(io.BytesIO(docx_bytes))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts += [c.text for c in row.cells]
    return "\n".join(parts)


def test_sample_passes_checks():
    assert check_fdd(_model(), "SCTASK0012345") == []


def test_checks_catch_broken_traceability_and_steps():
    bad = {**SAMPLE}
    bad["functional_requirements"] = [{
        **SAMPLE["functional_requirements"][0],
        "source_traceability": "TBC",
        "linked_test_scenario_id": "TS-99",
    }]
    bad["developer_steps"] = []
    joined = " ".join(check_fdd(_model(bad), "SCTASK0012345"))
    assert "lacks source traceability" in joined
    assert "TS-99" in joined
    assert "developer_steps is empty" in joined


def test_checks_catch_filler_record_sources_and_repetition():
    bad = {**SAMPLE}
    bad["technical_details"] = {**SAMPLE["technical_details"], "data_changes": ["Not applicable"]}
    bad["knowledge_sources"] = [{"file_or_folder": "SCTASK0012345", "section": "x", "used_for": "y"}]
    sentence = "The reporting dataset must expose the account region column for every sales row."
    bad["change_description"] = {**SAMPLE["change_description"], "summary": sentence}
    bad["current_vs_desired"] = {**SAMPLE["current_vs_desired"], "desired_state": sentence}
    joined = " ".join(check_fdd(_model(bad), "SCTASK0012345"))
    assert "filler text" in joined
    assert "ServiceNow record" in joined
    assert "Repetition" in joined


def test_checks_flag_too_long(monkeypatch):
    from fdd_agent import config

    monkeypatch.setattr(config, "FDD_MAX_WORDS", 50)
    assert any("Too long" in i for i in check_fdd(_model(), "SCTASK0012345"))
    assert word_count(_model()) > 50


def test_render_omits_empty_sections_and_section_9():
    data = render_fdd_docx(_model())
    assert data[:2] == b"PK"
    text = _doc_text(data)
    assert "Final Acceptance Criteria" not in text
    assert "Not applicable" not in text
    # Administrative tables, duplicate Proposed Solution, and standalone Success Criteria removed
    assert "Version History" not in text
    assert "Approver" not in text
    assert "Contacts" not in text
    assert "Proposed Solution" not in text
    assert "Success Criteria" not in text
    # Refined developer-friendly sections present
    assert "Change Overview" in text
    assert "Current vs Desired State" in text
    assert "Functional Requirements" in text
    assert "Developer Implementation Steps" in text
    assert "Dependencies, Assumptions and Open Questions" in text
    assert "User Acceptance Testing (UAT)" in text
    assert "Data and Field Mapping" not in text   # empty -> omitted
    assert "Sources Referenced" not in text       # no files used -> omitted
    assert "Out of Scope" not in text
    # Developer steps rendered as numbered steps, NOT a table (only FR + UAT tables in SAMPLE)
    doc = Document(io.BytesIO(data))
    assert len(doc.tables) == 2
    os.makedirs("output", exist_ok=True)
    with open("output/sample_fdd.docx", "wb") as f:
        f.write(data)


def test_render_shows_sources_only_when_files_used():
    with_src = {**SAMPLE, "knowledge_sources": [
        {"file_or_folder": "Finance SOPs/Refund process.md", "section": "Approval limits", "used_for": "FR-01 rule"}]}
    text = _doc_text(render_fdd_docx(_model(with_src)))
    assert "Sources Referenced" in text
    assert "Refund process.md" in text
