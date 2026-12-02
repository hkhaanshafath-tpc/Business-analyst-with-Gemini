"""Pydantic schema for the BA's concise, developer-friendly Functional Design Document.

Design rules (strict 5-page hard maximum, <= 2,200 words):
  * Compact document header only (Title, Request Item / Task ID, Project / BU, Version, Status).
    No administrative Contacts, Approval, or Version History tables.
  * Merged Change Overview (no duplicate Proposed Solution section).
  * Consolidated Technical Design (non-empty subsections only; Field Mapping table only when applicable).
  * Developer Implementation formatted as numbered actionable steps linked to FR IDs.
  * Consolidated Dependencies, Assumptions, and Open Questions / Implementation Blockers.
  * UAT table incorporates measurable acceptance criteria in Expected Result (no standalone Success Criteria).
  * Compact Source References table (files/attachments only, never ServiceNow record numbers).
  * Extra fields from legacy payloads (e.g. document_governance, proposed_solution, success_criteria)
    are safely ignored by Pydantic v2 default config for backward compatibility.
"""

from typing import List

from pydantic import BaseModel, Field


# ---------- Compact Document Header (no Contacts / Approval / Version History) ----------
class DocumentCover(BaseModel):
    document_title: str = Field(description="e.g. 'Functional Design Document - <short change title>'")
    change_request_id: str = Field(description="ServiceNow Request Item (RITM) and associated Task (SCTASK) numbers")
    project_name: str = Field(description="Project or Business Unit where available")
    document_version: str = Field(description="Version number, e.g. '0.1'")
    confidentiality_classification: str = Field(description="e.g. 'CONFIDENTIAL'")
    document_status: str = Field(default="Draft", description="Always 'Draft' for AI-generated FDDs")


# Legacy governance classes retained only for import compatibility (not part of FunctionalDesignDocument)
class Contact(BaseModel):
    name: str
    role: str = ""
    team_or_group: str = ""
    contact_details: str = "TBC"


class VersionEntry(BaseModel):
    version: str
    date: str = ""
    author: str = ""
    change_summary: str = ""


class Approval(BaseModel):
    approver_name: str
    role: str = ""
    approval_status: str = "Pending"
    date: str = "TBC"


class DocumentGovernance(BaseModel):
    contact_list: List[Contact] = Field(default_factory=list)
    version_history: List[VersionEntry] = Field(default_factory=list)
    functional_requirements_approval: List[Approval] = Field(default_factory=list)


# ---------- 1. Change Overview (merged Change Description + Proposed Solution) ----------
class ChangeDescription(BaseModel):
    summary: str = Field(
        description=(
            "Merged Change Overview: business objective, reason for change, requested outcome, "
            "and high-level proposed functional change. Max 4 concise sentences. Do not duplicate elsewhere."
        )
    )
    in_scope: List[str] = Field(description="In-scope systems and functionality. Max 5 short items.")
    out_of_scope: List[str] = Field(description="Only if explicitly supported; otherwise empty list.")


# ---------- 2. Current vs Desired State ----------
class CurrentVsDesired(BaseModel):
    current_state: str = Field(description="Concise existing system/process behaviour (max 3 sentences; do not repeat Change Overview).")
    gaps: List[str] = Field(description="Concrete deficiencies only if not already stated in current_state. Max 4; empty list if none.")
    desired_state: str = Field(description="Concise expected future behaviour (max 3 sentences; do not repeat Change Overview or FRs).")


# ---------- 3. Functional Requirements ----------
class FunctionalRequirement(BaseModel):
    req_id: str = Field(description="Unique ID e.g. 'FR-01', 'FR-02'")
    title: str = Field(description="Short specific requirement name")
    description: str = Field(description="Concise requirement: what system must do, trigger/condition, expected behaviour (max 2 sentences)")
    business_rule: str = Field(description="Exact condition, threshold, validation, calculation or eligibility rule; 'Standard validation' only if none evidenced")
    source_traceability: str = Field(
        description="Compact source ref: ticket field/variable or 'File > Page/Section [EV-xx]'"
    )
    linked_test_scenario_id: str = Field(description="ID of the matching UAT scenario, e.g. 'TS-01'")
    trigger_or_condition: str = Field(default="", description="Optional explicit trigger/condition if not already in description; else empty string.")
    expected_behaviour: str = Field(default="", description="Optional explicit expected output if not already in description; else empty string.")
    evidence_ids: List[str] = Field(default_factory=list, description="Optional Evidence Pack IDs supporting this requirement, e.g. ['EV-01'].")


# ---------- 4. Developer Implementation Steps (rendered as numbered steps, NOT a table) ----------
class DeveloperStep(BaseModel):
    step_no: int = Field(description="1, 2, 3 ... in execution order")
    component: str = Field(description="Exact system / module / table / flow / report / integration")
    action: str = Field(description="Concise imperative step title, e.g. 'Add Account.Region column to nightly extract view'")
    details: str = Field(
        description=(
            "Actionable developer instructions: configuration paths, field names, mappings, prerequisites, "
            "or explicit 'TBC - <missing detail>'. Explain HOW to implement; do NOT restate the FR description. Max 2 sentences."
        )
    )
    linked_req_ids: List[str] = Field(description="Requirement IDs this step implements, e.g. ['FR-01']")
    evidence_ids: List[str] = Field(default_factory=list, description="Optional Evidence Pack IDs grounding this step.")


# ---------- 5. Technical Design & 6. Dependencies / Assumptions / Blockers ----------
class FieldMapping(BaseModel):
    source_system: str
    source_field: str
    target_system: str
    target_field: str
    transformation_rule: str
    source_traceability: str = Field(description="Compact source document/page/section or Evidence ID")


class TechnicalDetails(BaseModel):
    process_flow: List[str] = Field(
        default_factory=list,
        description="Sequential steps (Trigger -> Input -> Validation -> Processing -> Action -> Output -> Exception). Empty list if not applicable.",
    )
    system_configuration_changes: List[str] = Field(
        description="Additional system configuration details NOT already in developer_steps. Empty list if none."
    )
    data_changes: List[str] = Field(
        description="Master data, entities, mandatory fields, validations NOT already in developer_steps. Empty list if none."
    )
    field_mapping: List[FieldMapping] = Field(
        description="Actual source-to-target mappings ONLY when evidenced in sources. Never duplicate in reporting narrative. Empty list if none."
    )
    integration_changes: List[str] = Field(
        description="Integration direction, trigger, payload, response, error handling NOT already in developer_steps. Empty list if none."
    )
    reporting_logic_changes: List[str] = Field(
        description="Reports, documents, filters, layout/logic NOT already in developer_steps or field_mapping. Empty list if none."
    )
    notifications_and_outputs: List[str] = Field(
        default_factory=list,
        description="Alerts, emails, or output delivery details (merged into Reporting and Outputs). Empty list if none.",
    )
    exception_handling: List[str] = Field(
        default_factory=list,
        description="Condition -> Expected system behaviour / error handling / notification / recovery. Empty list if none evidenced.",
    )
    technical_dependencies: List[str] = Field(
        description="Confirmed technical/business/config prerequisites ONLY (never missing info). Empty list if none."
    )
    assumptions: List[str] = Field(
        default_factory=list,
        description="Working assumptions clearly separated from dependencies and missing info. Empty list if none.",
    )
    implementation_blockers: List[str] = Field(
        default_factory=list,
        description="Critical missing specifications that block development start. Empty list if none.",
    )


# ---------- 7. User Acceptance Testing (UAT) - NO standalone Success Criteria ----------
class TestScenario(BaseModel):
    scenario_id: str = Field(description="TS-01, TS-02, ...")
    scenario: str = Field(description="Concise scenario validating a concrete outcome or business rule")
    test_actions: List[str] = Field(description="Concise ordered test steps")
    expected_result: str = Field(description="Measurable acceptance criterion & expected system outcome")
    linked_req_id: str = Field(description="Which requirement ID (e.g. 'FR-01') this scenario validates")
    preconditions: str = Field(default="", description="Optional test preconditions if evidenced; empty string if none.")


class TestingStrategy(BaseModel):
    test_scenarios: List[TestScenario]


# ---------- 8. Sources Referenced (files/attachments only) ----------
class KnowledgeSource(BaseModel):
    file_or_folder: str = Field(description="Document/file name (and folder) that was actually used")
    section: str = Field(description="Specific section/heading used, or 'Whole document' only if unsectioned")
    used_for: str = Field(description="Relevant requirement or implementation area, e.g. 'FR-02, FR-03 mappings' (max 8 words)")
    page_or_slide: str = Field(default="", description="Page or slide number if known, e.g. 'Page 4' or 'Slides 5 & 9'; empty string if unknown.")
    evidence_ids: List[str] = Field(default_factory=list, description="Evidence IDs from this source, e.g. ['EV-KF-01'].")


# ---------- Root ----------
class FunctionalDesignDocument(BaseModel):
    document_cover: DocumentCover
    change_description: ChangeDescription
    current_vs_desired: CurrentVsDesired
    functional_requirements: List[FunctionalRequirement]
    developer_steps: List[DeveloperStep]
    technical_details: TechnicalDetails
    testing_strategy_uat: TestingStrategy
    open_questions: List[str] = Field(
        description="Every 'TBC' item and unresolved gap the BA must clarify (with implementation impact). Empty list if none."
    )
    knowledge_sources: List[KnowledgeSource] = Field(
        description=(
            "ONLY real company documents/files/folders or ServiceNow attachments actually used. "
            "Never list ServiceNow task/RITM/REQ numbers. Empty list if none were used."
        )
    )
