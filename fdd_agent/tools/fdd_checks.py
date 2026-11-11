"""Deterministic (code-based) quality checks on the FDD draft.

Exposed to the reviewer agent as a tool so the LLM critique is grounded in
hard facts (missing sections, placeholders, broken traceability, etc.).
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



from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)

FORBIDDEN_PATTERNS = [r"\blorem\b", r"\bTODO\b", r"\bXXX\b", r"<[^>]{1,40}>", r"\[insert", r"\bN/A\b"]


def load_draft(raw: Any) -> FunctionalDesignDocument:
    if isinstance(raw, FunctionalDesignDocument):
        return raw
    if isinstance(raw, str):
        raw = json.loads(raw)
    return FunctionalDesignDocument.model_validate(raw)


def _walk(obj: Any, path: str = ""):
    """Yield (path, value) for every leaf string / list in the model dump."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        yield path, obj
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def check_fdd(draft: FunctionalDesignDocument, expected_task_number: str | None = None) -> list[str]:
    issues: list[str] = []
    data = draft.model_dump()
    tbc_count = 0

    for path, value in _walk(data):
        if isinstance(value, list):
            if not value and path not in ("open_questions",):
                issues.append(f"{path}: empty list - add content or a single 'Not applicable' entry.")
        elif isinstance(value, str):
            if not value.strip():
                issues.append(f"{path}: empty value.")
            if value.strip().upper().startswith("TBC"):
                tbc_count += 1
            for pat in FORBIDDEN_PATTERNS:
                if re.search(pat, value, re.IGNORECASE):
                    issues.append(f"{path}: contains placeholder/forbidden text matching '{pat}'.")

    cover = draft.document_cover
    if expected_task_number and expected_task_number.upper() not in cover.change_request_id.upper():
        issues.append(f"document_cover.change_request_id must include {expected_task_number}.")
    if "CONFIDENTIAL" not in cover.confidentiality_classification.upper():
        issues.append("document_cover.confidentiality_classification must state CONFIDENTIAL.")

    # Strict Requirements Traceability Matrix checks
    reqs = draft.desired_situation.functional_requirements
    scenarios = draft.testing_strategy_uat.test_scenarios

    req_ids = set()
    for req in reqs:
        if req.req_id in req_ids:
            issues.append(f"Duplicate requirement ID: {req.req_id}.")
        req_ids.add(req.req_id)

        if not req.source_traceability.strip() or req.source_traceability.strip().upper() == "TBC":
            issues.append(
                f"Requirement {req.req_id} ({req.title}) lacks source traceability. "
                "Must cite ticket description, variable name, work note, or attachment."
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

    if tbc_count and not draft.open_questions:
        issues.append(f"{tbc_count} 'TBC' items found but open_questions is empty - list each one.")
    if not draft.source_references:
        issues.append("source_references is empty - cite the ServiceNow records/attachments used.")
    return issues


# ============================== ADK TOOL ==============================
def run_fdd_checks(tool_context: ToolContext) -> dict:
    """Runs automated structural and completeness checks on the current FDD
    draft stored in session state. Call this before writing your review.

    Returns:
        dict with 'passed' (bool) and 'issues' (list of strings).
    """
    raw = tool_context.state.get("fdd_draft")
    if raw is None:
        logger.warning("[FDDChecks] No fdd_draft found in session state")
        return {"passed": False, "issues": ["No fdd_draft found in state."]}
    try:
        draft = load_draft(raw)
    except (ValidationError, json.JSONDecodeError) as exc:
        logger.warning("[FDDChecks] Draft validation against schema failed: %s", exc)
        return {"passed": False, "issues": [f"Draft does not match the FDD schema: {exc}"]}
    issues = check_fdd(draft, tool_context.state.get("task_number"))
    if issues:
        logger.warning(
            "[FDDChecks] Automated checks identified %d issue(s):\n%s",
            len(issues),
            "\n".join(f"  * {i}" for i in issues),
        )
    else:
        logger.info("[FDDChecks] All automated quality, completeness, and traceability checks PASSED (0 issues)")
    return {"passed": not issues, "issues": issues}
