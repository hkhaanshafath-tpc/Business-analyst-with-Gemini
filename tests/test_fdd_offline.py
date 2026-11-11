"""Offline tests: schema -> checks -> DOCX rendering (no ServiceNow / Gemini needed).

Run from ba_agent/:  python -m pytest -q
A sample DOCX is written to output/sample_fdd.docx so the BA can review the layout.
"""

import os

from fdd_agent.schemas.fdd import FunctionalDesignDocument
from fdd_agent.tools.fdd_checks import check_fdd
from fdd_agent.tools.fdd_renderer import render_fdd_docx

NA = ["Not applicable"]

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
                             "change_summary": "Initial draft generated from ServiceNow"}],
        "functional_requirements_approval": [{"approver_name": "Jane Doe", "role": "Business Owner",
                                              "approval_status": "Pending", "date": "TBC"}],
    },
    "change_description": {
        "change_description": "Add a Region filter to the monthly Sales Report.",
        "remedy_proposed_solution": "Introduce a Region prompt sourced from the CRM account region.",
        "functional_scope": ["Region filter on Sales Report"],
        "technical_scope": ["Reporting platform", "CRM extract"],
    },
    "current_process_and_functionality": {
        "current_situation": "Users export the report and filter manually in Excel.",
        "existing_process": ["Run report", "Export to Excel", "Filter by region manually"],
        "existing_system_behaviour": "Report shows all regions with no filter.",
        "deficiencies_identified_gaps": ["Manual filtering is slow and error-prone"],
    },
    "desired_situation": {
        "business_objectives": ["Reduce manual effort for regional managers"],
        "expected_outcomes": ["Regional managers see only their region's data"],
        "functional_requirements": [
            {
                "req_id": "FR-01",
                "title": "Region prompt filter",
                "description": "Sales Report shall provide a dropdown prompt to filter records by account region.",
                "business_rule": "Values populate from CRM Account.Region. Default is 'All regions'.",
                "source_traceability": "SCTASK0012345 Description: 'Need region dropdown on monthly sales report'",
                "linked_test_scenario_id": "TS-01",
            }
        ],
    },
    "technical_system_changes": {
        "system_configuration_changes": ["Add Region prompt to report definition"],
        "data_changes": ["Include account region in the CRM extract"],
        "integration_changes": NA,
        "reporting_logic_changes": ["Filter dataset by selected region"],
        "technical_dependencies": ["CRM extract change deployed before report change"],
    },
    "reporting_and_configuration_details": {
        "report_modifications": ["Sales Report: new Region prompt"],
        "field_mapping": [
            {
                "source_system": "CRM",
                "source_field": "Account.Region",
                "target_system": "Reporting",
                "target_field": "region",
                "transformation_rule": "Direct mapping",
                "source_traceability": "SCTASK0012345 Work Note 2026-10-30",
            }
        ],
        "data_flow": ["CRM nightly extract", "Load to reporting dataset", "Report applies filter"],
        "configuration_rules": ["Default value: All regions"],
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
    "final_acceptance_criteria": {
        "functional_validation": ["Region filter works for all regions"],
        "data_integrity": ["Totals per region match CRM"],
        "business_compliance": NA,
        "reporting_accuracy": ["Report totals equal sum of regional totals"],
        "historical_data_validation": ["Previous 12 months filter correctly"],
    },
    "open_questions": ["Contact details for Jane Doe"],
    "source_references": ["SCTASK0012345", "RITM0011111"],
}


def test_sample_passes_checks():
    fdd = FunctionalDesignDocument.model_validate(SAMPLE)
    assert check_fdd(fdd, "SCTASK0012345") == []


def test_checks_catch_broken_traceability():
    bad = {**SAMPLE}
    # Break traceability: requirement points to TS-99 which doesn't exist
    bad["desired_situation"] = {
        **SAMPLE["desired_situation"],
        "functional_requirements": [
            {
                "req_id": "FR-01",
                "title": "Untraced Req",
                "description": "Some description",
                "business_rule": "Standard validation",
                "source_traceability": "TBC",  # invalid
                "linked_test_scenario_id": "TS-99",  # non-existent
            }
        ],
    }
    issues = check_fdd(FunctionalDesignDocument.model_validate(bad), "SCTASK0012345")
    joined = " ".join(issues)
    assert "lacks source traceability" in joined
    assert "TS-99" in joined


def test_render_docx():
    data = render_fdd_docx(FunctionalDesignDocument.model_validate(SAMPLE))
    assert data[:2] == b"PK"  # DOCX is a zip
    os.makedirs("output", exist_ok=True)
    with open("output/sample_fdd.docx", "wb") as f:
        f.write(data)
