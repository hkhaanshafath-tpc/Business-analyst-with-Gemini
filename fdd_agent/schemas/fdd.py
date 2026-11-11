"""Pydantic schema mirroring the BA's Standard Functional Design Document.

Enforces:
  * Strict Requirements Traceability Matrix (RTM): every functional requirement
    must have a unique ID (FR-01, FR-02...), explicit source provenance, and
    linkage to a UAT test scenario (TS-01...).
  * Unknown / not stated in sources  -> "TBC - <what is needed>"
  * Not relevant for this change     -> "Not applicable"
"""

from typing import List

from pydantic import BaseModel, Field


# ---------- 1. Document Cover ----------
class DocumentCover(BaseModel):
    document_title: str = Field(description="e.g. 'Functional Design Document - <short change title>'")
    change_request_id: str = Field(description="ServiceNow task number, plus RITM/REQ numbers if known")
    project_name: str
    document_version: str = Field(description="Use '0.1 (Draft)' for agent-generated documents")
    confidentiality_classification: str


# ---------- 2. Document Governance ----------
class Contact(BaseModel):
    name: str
    role: str = Field(description="e.g. Requestor, Assignee, Business Analyst, Business Owner")
    team_or_group: str
    contact_details: str = Field(description="Email/phone if present in sources, else 'TBC'")


class VersionEntry(BaseModel):
    version: str
    date: str = Field(description="YYYY-MM-DD")
    author: str
    change_summary: str


class Approval(BaseModel):
    approver_name: str
    role: str
    approval_status: str = Field(description="'Pending' unless approval is evidenced in sources")
    date: str


class DocumentGovernance(BaseModel):
    contact_list: List[Contact]
    version_history: List[VersionEntry]
    functional_requirements_approval: List[Approval]


# ---------- 3. Change Description ----------
class ChangeDescription(BaseModel):
    change_description: str
    remedy_proposed_solution: str
    functional_scope: List[str] = Field(description="In-scope functional items, one per entry")
    technical_scope: List[str] = Field(description="Systems/components impacted, one per entry")


# ---------- 4. Current Process & Functionality ----------
class CurrentProcess(BaseModel):
    current_situation: str
    existing_process: List[str] = Field(description="Ordered process steps as they work today")
    existing_system_behaviour: str
    deficiencies_identified_gaps: List[str]


# ---------- 5. Desired Situation (with strict Traceability) ----------
class FunctionalRequirement(BaseModel):
    req_id: str = Field(description="Unique ID e.g. 'FR-01', 'FR-02'")
    title: str = Field(description="Short concise requirement name")
    description: str = Field(description="Detailed requirement statement: who, what system, condition, and action")
    business_rule: str = Field(description="Validation logic, calculations, or conditions; or 'Standard validation'")
    source_traceability: str = Field(
        description="Exact citation from sources, e.g. 'SCTASK0012345 Description', 'RITM Variable: Region', or 'Attachment BRD.docx (Sec 3.2)'"
    )
    linked_test_scenario_id: str = Field(description="ID of the matching UAT scenario, e.g. 'TS-01'")


class DesiredSituation(BaseModel):
    business_objectives: List[str]
    expected_outcomes: List[str]
    functional_requirements: List[FunctionalRequirement] = Field(
        description="Detailed functional requirements with explicit source traceability and linked test scenario"
    )


# ---------- 6. Technical / System Changes ----------
class TechnicalChanges(BaseModel):
    system_configuration_changes: List[str]
    data_changes: List[str]
    integration_changes: List[str]
    reporting_logic_changes: List[str]
    technical_dependencies: List[str]


# ---------- 7. Reporting & Configuration Details ----------
class FieldMapping(BaseModel):
    source_system: str
    source_field: str
    target_system: str
    target_field: str
    transformation_rule: str
    source_traceability: str = Field(description="Where this mapping was specified or inferred, or 'Not applicable'")


class ReportingConfiguration(BaseModel):
    report_modifications: List[str]
    field_mapping: List[FieldMapping]
    data_flow: List[str] = Field(description="Ordered steps of how data moves source -> target")
    configuration_rules: List[str]


# ---------- 8. Testing Strategy (UAT) ----------
class TestScenario(BaseModel):
    scenario_id: str = Field(description="TS-01, TS-02, ...")
    scenario: str
    test_actions: List[str]
    expected_result: str
    linked_req_id: str = Field(description="Which requirement ID (e.g. 'FR-01') this scenario validates")


class TestingStrategy(BaseModel):
    test_scenarios: List[TestScenario]
    success_criteria: List[str]


# ---------- 9. Final Acceptance Criteria ----------
class AcceptanceCriteria(BaseModel):
    functional_validation: List[str]
    data_integrity: List[str]
    business_compliance: List[str]
    reporting_accuracy: List[str]
    historical_data_validation: List[str]


# ---------- Root ----------
class FunctionalDesignDocument(BaseModel):
    document_cover: DocumentCover
    document_governance: DocumentGovernance
    change_description: ChangeDescription
    current_process_and_functionality: CurrentProcess
    desired_situation: DesiredSituation
    technical_system_changes: TechnicalChanges
    reporting_and_configuration_details: ReportingConfiguration
    testing_strategy_uat: TestingStrategy
    final_acceptance_criteria: AcceptanceCriteria
    open_questions: List[str] = Field(
        description="Every 'TBC' item and any ambiguity the BA must resolve before sign-off"
    )
    source_references: List[str] = Field(
        description="ServiceNow records, attachments and links the content was derived from"
    )
