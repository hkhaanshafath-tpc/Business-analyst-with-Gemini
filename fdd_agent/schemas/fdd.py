"""Pydantic schema for the BA's compact Functional Design Document.

Design rules (driven by BA/developer review):
  * Short: the rendered document must fit ~5 pages. Say each fact once.
  * Only sections that add value for a developer exist. Optional parts are modelled
    as lists/objects that may be EMPTY - empty parts are omitted from the document
    (never filled with "Not applicable").
  * Strict traceability: every functional requirement has a source and a linked UAT
    scenario. Developer steps link back to requirement IDs.
  * Unknown / not stated in sources -> "TBC - <what is needed>" (and add to open_questions).
"""

from typing import List

from pydantic import BaseModel, Field


# ---------- Page 1: Cover + Governance ----------
class DocumentCover(BaseModel):
    document_title: str = Field(description="e.g. 'Functional Design Document - <short change title>'")
    change_request_id: str = Field(description="ServiceNow task number, plus RITM/REQ numbers if known")
    project_name: str
    document_version: str = Field(description="Use '0.1 (Draft)' for agent-generated documents")
    confidentiality_classification: str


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


# ---------- 1. Change Description ----------
class ChangeDescription(BaseModel):
    summary: str = Field(description="What is changing and why. Max 3 sentences.")
    proposed_solution: str = Field(description="How the change will be delivered. Max 4 sentences.")
    in_scope: List[str] = Field(description="Short in-scope items (functional and technical). Max 6.")
    out_of_scope: List[str] = Field(description="Only if explicitly relevant; otherwise an empty list.")


# ---------- 2. Current vs Desired ----------
class CurrentVsDesired(BaseModel):
    current_state: str = Field(description="How it works today, specific to this company/system. Max 4 sentences.")
    gaps: List[str] = Field(description="Concrete deficiencies. Max 5. Empty list if none are stated.")
    desired_state: str = Field(description="How it must work after the change. Do not repeat the requirements.")


# ---------- 3. Functional Requirements ----------
class FunctionalRequirement(BaseModel):
    req_id: str = Field(description="Unique ID e.g. 'FR-01', 'FR-02'")
    title: str = Field(description="Short requirement name")
    description: str = Field(description="One or two sentences: who, what system, condition, action")
    business_rule: str = Field(description="Validation logic, calculation or condition; 'Standard validation' if none")
    source_traceability: str = Field(
        description="Exact source: ticket field/variable/work note, or the company document (file name > section)"
    )
    linked_test_scenario_id: str = Field(description="ID of the matching UAT scenario, e.g. 'TS-01'")


# ---------- 4. Developer Implementation Steps ----------
class DeveloperStep(BaseModel):
    step_no: int = Field(description="1, 2, 3 ... in execution order")
    component: str = Field(description="System / table / flow / report / integration the step applies to")
    action: str = Field(description="Imperative instruction, e.g. 'Add field u_region (Choice) to sc_task form'")
    details: str = Field(description="Specifics a developer needs: names, values, conditions, order. Max 2 sentences.")
    linked_req_ids: List[str] = Field(description="Requirement IDs this step implements, e.g. ['FR-01']")


# ---------- 5. Technical Details (all parts optional -> empty list = omitted) ----------
class FieldMapping(BaseModel):
    source_system: str
    source_field: str
    target_system: str
    target_field: str
    transformation_rule: str
    source_traceability: str = Field(description="Where this mapping was specified or inferred")


class TechnicalDetails(BaseModel):
    system_configuration_changes: List[str] = Field(description="Empty list if none")
    data_changes: List[str] = Field(description="Empty list if none")
    integration_changes: List[str] = Field(description="Empty list if none")
    reporting_logic_changes: List[str] = Field(description="Empty list if none")
    field_mapping: List[FieldMapping] = Field(description="Empty list unless the sources specify mappings")
    technical_dependencies: List[str] = Field(description="Empty list if none")


# ---------- 6. Testing Strategy (UAT) - unchanged format ----------
class TestScenario(BaseModel):
    scenario_id: str = Field(description="TS-01, TS-02, ...")
    scenario: str
    test_actions: List[str]
    expected_result: str
    linked_req_id: str = Field(description="Which requirement ID (e.g. 'FR-01') this scenario validates")


class TestingStrategy(BaseModel):
    test_scenarios: List[TestScenario]
    success_criteria: List[str]


# ---------- Knowledge sources actually used ----------
class KnowledgeSource(BaseModel):
    file_or_folder: str = Field(description="Document/file name (and folder) that was actually used")
    section: str = Field(description="Section/heading used, or 'Whole document'")
    used_for: str = Field(description="What it informed, e.g. 'FR-02 business rule' (max 10 words)")


# ---------- Root ----------
class FunctionalDesignDocument(BaseModel):
    document_cover: DocumentCover
    document_governance: DocumentGovernance
    change_description: ChangeDescription
    current_vs_desired: CurrentVsDesired
    functional_requirements: List[FunctionalRequirement]
    developer_steps: List[DeveloperStep]
    technical_details: TechnicalDetails
    testing_strategy_uat: TestingStrategy
    open_questions: List[str] = Field(
        description="Every 'TBC' item and ambiguity the BA must resolve. Empty list if none."
    )
    knowledge_sources: List[KnowledgeSource] = Field(
        description=(
            "ONLY company documents/files/folders actually used (from the Knowledge Fabric or attachments). "
            "Never list ServiceNow task/RITM/REQ numbers. Empty list if none were used."
        )
    )
