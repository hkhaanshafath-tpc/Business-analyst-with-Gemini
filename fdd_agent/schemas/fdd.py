"""Pydantic schema for the BA's compact, evidence-grounded Functional Design Document.

Design rules (driven by BA/developer review):
  * Short: target <= 5 pages, hard cap 6 pages, <= 2,200 words. Say each fact once.
  * Implementation-first: prioritize specific requirements, developer steps, business rules,
    field mappings, process flow, exception handling, and UAT over boilerplate prose.
  * Optional parts are modelled as empty strings or empty lists - empty parts are omitted
    from the rendered document (never filled with "Not applicable").
  * Strict traceability: every functional requirement has a source and a linked UAT
    scenario. Developer steps link back to requirement IDs and evidence IDs where available.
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


# ---------- 1. Executive Summary / Change Overview ----------
class ChangeDescription(BaseModel):
    summary: str = Field(description="What is requested, why it is needed, expected outcome. Max 3 sentences.")
    proposed_solution: str = Field(description="How the change will be delivered. Max 3 sentences.")
    in_scope: List[str] = Field(description="In-scope systems and functionality. Max 6 short items.")
    out_of_scope: List[str] = Field(description="Only if explicitly supported; otherwise empty list.")


# ---------- 2. Scope and Current vs Desired State ----------
class CurrentVsDesired(BaseModel):
    current_state: str = Field(description="Existing process/system behaviour grounded in evidence. Max 3 sentences.")
    gaps: List[str] = Field(description="Concrete deficiencies. Max 5. Empty list if none are stated.")
    desired_state: str = Field(description="Expected post-change behaviour without repeating requirements. Max 3 sentences.")


# ---------- 3. Functional Requirements ----------
class FunctionalRequirement(BaseModel):
    req_id: str = Field(description="Unique ID e.g. 'FR-01', 'FR-02'")
    title: str = Field(description="Short specific requirement name")
    description: str = Field(description="Concrete statement: who, what system/object, trigger/condition, expected behaviour")
    business_rule: str = Field(description="Exact condition, threshold, validation, calculation or eligibility rule; 'Standard validation' only if none evidenced")
    source_traceability: str = Field(
        description="Exact source: ticket field/variable/work note, or company document (file > page/section, EV-xx)"
    )
    linked_test_scenario_id: str = Field(description="ID of the matching UAT scenario, e.g. 'TS-01'")
    trigger_or_condition: str = Field(default="", description="Optional explicit trigger or precondition; empty string if covered in description.")
    expected_behaviour: str = Field(default="", description="Optional explicit system output/action; empty string if covered in description.")
    evidence_ids: List[str] = Field(default_factory=list, description="Optional Evidence Pack IDs supporting this requirement, e.g. ['EV-01'].")


# ---------- 4. Functional & Implementation Design (Developer Steps + Technical Details) ----------
class DeveloperStep(BaseModel):
    step_no: int = Field(description="1, 2, 3 ... in execution order")
    component: str = Field(description="Exact system / module / table / flow / report / integration the step applies to")
    action: str = Field(description="Specific imperative action with exact names/values (never generic 'configure mappings')")
    details: str = Field(description="Concrete implementation specifics from evidence: field names, values, conditions, order, or explicit 'TBC - <gap>'. Max 2 sentences.")
    linked_req_ids: List[str] = Field(description="Requirement IDs this step implements, e.g. ['FR-01']")
    evidence_ids: List[str] = Field(default_factory=list, description="Optional Evidence Pack IDs grounding this step, e.g. ['EV-ATT-01'].")


class FieldMapping(BaseModel):
    source_system: str
    source_field: str
    target_system: str
    target_field: str
    transformation_rule: str
    source_traceability: str = Field(description="Exact source document/page/section or Evidence ID")


class TechnicalDetails(BaseModel):
    system_configuration_changes: List[str] = Field(description="Concrete config/setup parameters not already in developer_steps. Empty list if none.")
    data_changes: List[str] = Field(description="Master data, entities, mandatory fields, validations. Empty list if none.")
    integration_changes: List[str] = Field(description="Systems, direction, trigger, payload, response, error handling. Empty list if none.")
    reporting_logic_changes: List[str] = Field(description="Reports, documents, fields, filters, logic. Empty list if none.")
    field_mapping: List[FieldMapping] = Field(description="Empty list unless sources specify mappings.")
    technical_dependencies: List[str] = Field(description="Confirmed technical/business/config dependencies & prerequisites. Empty list if none.")
    process_flow: List[str] = Field(
        default_factory=list,
        description="Sequential steps (Trigger -> Input -> Validation -> Processing -> System action -> Output -> Exception). Empty list if not applicable.",
    )
    exception_handling: List[str] = Field(
        default_factory=list,
        description="Known exception/failure scenarios: Condition -> Behaviour -> Error handling/notification/recovery. Empty list if none evidenced.",
    )
    notifications_and_outputs: List[str] = Field(
        default_factory=list,
        description="Required notifications, alerts, or output delivery requirements. Empty list if none.",
    )
    assumptions: List[str] = Field(
        default_factory=list,
        description="Confirmed or necessary working assumptions clearly distinguished from dependencies. Empty list if none.",
    )
    implementation_blockers: List[str] = Field(
        default_factory=list,
        description="Critical missing details that block development start. Empty list if none.",
    )


# ---------- 6. Testing Strategy (UAT) ----------
class TestScenario(BaseModel):
    scenario_id: str = Field(description="TS-01, TS-02, ...")
    scenario: str
    test_actions: List[str]
    expected_result: str
    linked_req_id: str = Field(description="Which requirement ID (e.g. 'FR-01') this scenario validates")
    preconditions: str = Field(default="", description="Optional test preconditions/setup if supported by evidence; empty string if none.")


class TestingStrategy(BaseModel):
    test_scenarios: List[TestScenario]
    success_criteria: List[str]


# ---------- 7. Source Traceability (files/folders actually used) ----------
class KnowledgeSource(BaseModel):
    file_or_folder: str = Field(description="Document/file name (and folder) that was actually used")
    section: str = Field(description="Section/heading used, or 'Whole document' only if document has no sections")
    used_for: str = Field(description="What it informed, e.g. 'FR-02 business rule' (max 10 words)")
    page_or_slide: str = Field(default="", description="Page or slide number if known, e.g. 'Page 4' or 'Slide 7'; empty string if unknown.")
    evidence_ids: List[str] = Field(default_factory=list, description="Evidence IDs from this source, e.g. ['EV-KF-01'].")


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
        description="Every 'TBC' item and unresolved gap the BA must clarify (include why it matters/impact). Empty list if none."
    )
    knowledge_sources: List[KnowledgeSource] = Field(
        description=(
            "ONLY company documents/files/folders or ServiceNow attachments actually used. "
            "Never list ServiceNow task/RITM/REQ numbers. Empty list if none were used."
        )
    )
