"""Deterministic (code-based) quality checks on the FDD draft.

Exposed to the reviewer agent as a tool so the LLM critique is grounded in
hard facts: traceability, developer-step linkage, filler text, repetition,
task numbers wrongly listed as sources, and the length budget.
"""

import json
import logging
import re
from typing import Any

try:
    from google.adk.tools import ToolContext
except ImportError:
    ToolContext = Any  # type: ignore
from pydantic import ValidationError

from .. import config
from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)

FORBIDDEN_PATTERNS = [r"\blorem\b", r"\bTODO\b", r"\bXXX\b", r"<[^>]{1,40}>", r"\[insert", r"\bN/A\b"]
FILLER_RE = re.compile(r"^\s*(not applicable|none|n/?a|nil|-)\.?\s*$", re.IGNORECASE)
RECORD_NUMBER_RE = re.compile(r"\b(SCTASK|RITM|REQ|INC|CHG|TASK)\d{5,}\b", re.IGNORECASE)


def load_draft(raw: Any) -> FunctionalDesignDocument:
    if isinstance(raw, FunctionalDesignDocument):
        return raw
    if isinstance(raw, str):
        raw = json.loads(raw)
    return FunctionalDesignDocument.model_validate(raw)


def _leaves(obj: Any, path: str = ""):
    """Yield (path, string) for every string leaf."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _leaves(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _leaves(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


def word_count(draft: FunctionalDesignDocument) -> int:
    return sum(len(v.split()) for _, v in _leaves(draft.model_dump()))


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if len(s.split()) >= 8]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower())


def check_fdd(draft: FunctionalDesignDocument, expected_task_number: str | None = None) -> list[str]:
    issues: list[str] = []
    data = draft.model_dump()
    tbc_count = 0

    seen_sentences: dict[str, str] = {}
    for path, value in _leaves(data):
        if not value.strip():
            issues.append(f"{path}: empty value - remove the item or fill it.")
            continue
        if FILLER_RE.match(value):
            issues.append(f"{path}: filler text '{value.strip()}' - omit it (use an empty list) instead.")
        if value.strip().upper().startswith("TBC"):
            tbc_count += 1
        for pat in FORBIDDEN_PATTERNS:
            if re.search(pat, value, re.IGNORECASE):
                issues.append(f"{path}: contains placeholder/forbidden text matching '{pat}'.")
        for sent in _sentences(value):
            key = _norm(sent)
            prev = seen_sentences.get(key)
            if prev and prev != path:
                issues.append(f"Repetition: the same sentence appears in {prev} and {path}. State it once.")
            else:
                seen_sentences[key] = path

    cover = draft.document_cover
    if expected_task_number and expected_task_number.upper() not in cover.change_request_id.upper():
        issues.append(f"document_cover.change_request_id must include {expected_task_number}.")
    if "CONFIDENTIAL" not in cover.confidentiality_classification.upper():
        issues.append("document_cover.confidentiality_classification must state CONFIDENTIAL.")

    # Requirements Traceability
    reqs = draft.functional_requirements
    scenarios = draft.testing_strategy_uat.test_scenarios
    if not reqs:
        issues.append("functional_requirements is empty.")

    req_ids = set()
    for req in reqs:
        if req.req_id in req_ids:
            issues.append(f"Duplicate requirement ID: {req.req_id}.")
        req_ids.add(req.req_id)
        src = req.source_traceability.strip()
        if not src or src.upper() == "TBC":
            issues.append(
                f"Requirement {req.req_id} ({req.title}) lacks source traceability. "
                "Cite a ticket field/variable/work note or a company document (file > section)."
            )

    scenario_ids = set()
    for s in scenarios:
        if s.scenario_id in scenario_ids:
            issues.append(f"Duplicate test scenario ID: {s.scenario_id}.")
        scenario_ids.add(s.scenario_id)
        if not s.test_actions:
            issues.append(f"Test scenario {s.scenario_id} has no test actions.")
        if s.linked_req_id not in req_ids:
            issues.append(
                f"Test scenario {s.scenario_id} links to unknown requirement '{s.linked_req_id}'. "
                f"Available requirements: {sorted(req_ids)}."
            )

    for req in reqs:
        if req.linked_test_scenario_id not in scenario_ids:
            issues.append(
                f"Requirement {req.req_id} links to unknown test scenario '{req.linked_test_scenario_id}'. "
                f"Available scenarios: {sorted(scenario_ids)}."
            )

    if reqs and len(scenarios) < len(reqs):
        issues.append(
            f"Coverage gap: {len(scenarios)} UAT scenarios for {len(reqs)} requirements. "
            "Every requirement must have at least one test scenario."
        )

    # Developer steps
    steps = draft.developer_steps
    if not steps:
        issues.append("developer_steps is empty - give the developer ordered, concrete steps.")
    covered: set[str] = set()
    for st in steps:
        if not st.linked_req_ids:
            issues.append(f"Developer step {st.step_no} has no linked requirement ID.")
        for rid in st.linked_req_ids:
            covered.add(rid)
            if rid not in req_ids:
                issues.append(f"Developer step {st.step_no} links to unknown requirement '{rid}'.")
    for rid in sorted(req_ids - covered):
        issues.append(f"Requirement {rid} is not implemented by any developer step.")

    # Sources: files/folders only, never record numbers
    for k in draft.knowledge_sources:
        if RECORD_NUMBER_RE.search(k.file_or_folder):
            issues.append(
                f"knowledge_sources lists a ServiceNow record ('{k.file_or_folder}'). "
                "List only company files/folders that were actually used."
            )

    if tbc_count and not draft.open_questions:
        issues.append(f"{tbc_count} 'TBC' items found but open_questions is empty - list each one.")

    # Length budget
    words = word_count(draft)
    if words > config.FDD_MAX_WORDS:
        issues.append(
            f"Too long: {words} words (budget {config.FDD_MAX_WORDS}, ~{config.FDD_MAX_PAGES} pages). "
            "Cut repetition and generic text; keep specific, developer-relevant detail."
        )
    return issues


# ============================ PURE VALIDATION ============================
def validate_draft(raw: Any, task_number: str | None = None) -> tuple[FunctionalDesignDocument | None, list[str]]:
    """Deterministically validates a raw draft (model / dict / JSON string).

    Returns (draft_or_None, issues). Never raises; a draft that cannot be parsed yields
    (None, [reason]). Stateless, so it is safe to call any number of times.
    """
    if raw is None:
        return None, ["No fdd_draft found in state."]
    try:
        draft = load_draft(raw)
    except (ValidationError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return None, [f"Draft does not match the FDD schema: {exc}"]
    return draft, check_fdd(draft, task_number)


def format_validation_report(issues: list[str]) -> str:
    """Text injected into the reviewer/refiner prompts."""
    if not issues:
        return "PASSED - 0 issues."
    return f"FAILED - {len(issues)} issue(s):\n" + "\n".join(f"- {i}" for i in issues)


def run_fdd_checks(tool_context: ToolContext) -> dict:
    """Stateless convenience wrapper (NOT registered on any agent). Validation is run
    by the pipeline in Python; LLM agents never call it.

    Returns:
        dict with 'passed' (bool) and 'issues' (list of strings).
    """
    raw = tool_context.state.get("fdd_draft") or tool_context.state.get("fdd_draft_json")
    _, issues = validate_draft(raw, tool_context.state.get("task_number"))
    return {"passed": not issues, "issues": issues}

