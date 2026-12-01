"""Deterministic (code-based) quality and developer-readiness checks on the FDD draft.

Evaluates:
  * Schema validity & completeness
  * Bidirectional traceability (FR <-> UAT, FR <-> Developer Steps, source traceability)
  * Generic / vague developer-step anti-pattern detection
  * Filler text & cross-section repetition detection
  * ServiceNow record numbers mistakenly placed in knowledge_sources
  * Gap transparency (TBC items backed by open_questions)
  * Strict word budget enforcement (`config.FDD_MAX_WORDS`)
  * Structured Developer-Readiness summary for the Reviewer and observability logs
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

# Optional string fields where "" cleanly means "omitted" (must not trigger empty-leaf errors)
OPTIONAL_STRING_LEAVES = {"trigger_or_condition", "expected_behaviour", "preconditions", "page_or_slide"}

# Anti-pattern phrases that indicate vague, non-developer-ready boilerplate when no concrete specifics exist
GENERIC_STEP_PATTERNS = [
    re.compile(r"\b(?:configure|set\s*up|setup)\s+(?:the\s+)?(?:relevant\s+)?(?:integration|interface)\s+mappings?\b", re.IGNORECASE),
    re.compile(r"\bupdate\s+(?:the\s+)?system\s+mappings?\b", re.IGNORECASE),
    re.compile(r"\bimplement\s+(?:the\s+)?business\s+logic\b", re.IGNORECASE),
    re.compile(r"\bconfigure\s+(?:the\s+)?routing\b", re.IGNORECASE),
    re.compile(r"\bvalidate\s+data\b", re.IGNORECASE),
    re.compile(r"\bensure\s+(?:the\s+)?functionality\s+works\b", re.IGNORECASE),
    re.compile(r"\bperform\s+(?:the\s+)?necessary\s+(?:configuration|changes|updates)\b", re.IGNORECASE),
    re.compile(r"\bfollow\s+[\w\s]{0,20}baseline\s+configuration\s+standards\b", re.IGNORECASE),
]

# Signals that a developer step DOES carry concrete implementation specifics (or explicitly flags a TBC gap)
_CONCRETE_DETAIL_RE = re.compile(
    r"(\bTBC\b|\bEV-[A-Z0-9-]+\b|'[^']{2,}'|\"[^\"]{2,}\"|\b[a-z]+_[a-z0-9_]+\b|"
    r"\b[A-Z]{2,}_[A-Z0-9_]+\b|\b[A-Z][a-zA-Z0-9]+\.[A-Za-z][A-Za-z0-9_]+\b|"
    r"\b\d+(?:\.\d+)?\s*(?:%|eur|usd|days?|hours?|mins?|sec|ms|gb|mb|kb)\b|"
    r"\b(?:endpoint|uri|url|table|column|field|status\s*=|where\s+|if\s+|when\s+|trigger\s*=)\b)",
    re.IGNORECASE,
)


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


def _leaf_field_name(path: str) -> str:
    tail = path.rsplit(".", 1)[-1]
    return tail.split("[", 1)[0]


def word_count(draft: FunctionalDesignDocument) -> int:
    return sum(len(v.split()) for _, v in _leaves(draft.model_dump()) if v.strip())


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if len(s.split()) >= 8]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower())


def find_generic_steps(draft: FunctionalDesignDocument) -> list[str]:
    """Identify vague developer steps that match boilerplate anti-patterns without concrete details or TBC."""
    findings: list[str] = []
    for st in draft.developer_steps:
        combined = f"{st.action}. {st.details}"
        matched = next((p.pattern for p in GENERIC_STEP_PATTERNS if p.search(combined)), None)
        if matched and not _CONCRETE_DETAIL_RE.search(combined):
            findings.append(
                f"developer_steps[{st.step_no - 1}] (Step {st.step_no} - {st.component}): "
                "generic/vague implementation instruction without concrete field/mapping/value specifics "
                "or explicit 'TBC - <missing detail>'."
            )
    return findings


def check_fdd(draft: FunctionalDesignDocument, expected_task_number: str | None = None) -> list[str]:
    issues: list[str] = []
    data = draft.model_dump()
    tbc_count = 0

    seen_sentences: dict[str, str] = {}
    for path, value in _leaves(data):
        field_name = _leaf_field_name(path)
        if not value.strip():
            if field_name in OPTIONAL_STRING_LEAVES:
                continue
            issues.append(f"{path}: empty value - remove the item or fill it.")
            continue
        if FILLER_RE.match(value):
            issues.append(f"{path}: filler text '{value.strip()}' - omit it (use an empty list) instead.")
        if "TBC" in value.upper() and re.search(r"\bTBC\b", value, re.IGNORECASE):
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
                "Cite a ticket field/variable/work note or a company document (file > page/section)."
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

    # Developer steps coverage & anti-generic specificity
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

    issues.extend(find_generic_steps(draft))

    # Sources: files/folders only, never record numbers
    for k in draft.knowledge_sources:
        if RECORD_NUMBER_RE.search(k.file_or_folder):
            issues.append(
                f"knowledge_sources lists a ServiceNow record ('{k.file_or_folder}'). "
                "List only company files/folders that were actually used."
            )

    if tbc_count and not draft.open_questions:
        issues.append(f"{tbc_count} 'TBC' items found but open_questions is empty - list each one.")

    # Length budget (strictly preserved at config.FDD_MAX_WORDS = 2200)
    words = word_count(draft)
    if words > config.FDD_MAX_WORDS:
        issues.append(
            f"Too long: {words} words (budget {config.FDD_MAX_WORDS}, ~{config.FDD_MAX_PAGES} pages). "
            "Cut repetition and generic text; keep specific, developer-relevant detail."
        )
    return issues


def evaluate_developer_readiness(
    draft: FunctionalDesignDocument,
    expected_task_number: str | None = None,
) -> dict[str, Any]:
    """Produce a structured deterministic developer-readiness assessment."""
    issues = check_fdd(draft, expected_task_number)
    generic_findings = find_generic_steps(draft)
    words = word_count(draft)

    reqs = draft.functional_requirements
    steps = draft.developer_steps
    scenarios = draft.testing_strategy_uat.test_scenarios
    td = draft.technical_details

    specific_steps = max(0, len(steps) - len(generic_findings))
    specificity_ratio = round(specific_steps / max(1, len(steps)), 2) if steps else 0.0
    traceable_reqs = sum(1 for r in reqs if r.source_traceability.strip() and r.source_traceability.strip().upper() != "TBC")
    traceability_ratio = round(traceable_reqs / max(1, len(reqs)), 2) if reqs else 0.0
    has_exception_uat = any(
        re.search(r"\b(error|invalid|fail|exception|reject|negative|boundary|missing)\b", f"{s.scenario} {s.expected_result}", re.IGNORECASE)
        for s in scenarios
    )

    missing_details: list[str] = []
    if not td.process_flow and len(reqs) >= 3:
        missing_details.append("No sequential process_flow documented (add if evidenced in sources).")
    if not td.exception_handling and not has_exception_uat:
        missing_details.append("No exception handling or negative/error UAT scenario documented.")
    if any(k.section.strip().lower() == "whole document" for k in draft.knowledge_sources):
        missing_details.append("One or more knowledge_sources cite 'Whole document' instead of a specific section/page/slide.")

    if not issues and specificity_ratio >= 0.85 and traceability_ratio >= 0.9:
        assessment = "READY"
    elif len(issues) <= 3 and len(reqs) > 0 and len(steps) > 0:
        assessment = "NEEDS_REFINEMENT"
    else:
        assessment = "INSUFFICIENT"

    return {
        "readiness_assessment": assessment,
        "word_count": words,
        "word_budget": config.FDD_MAX_WORDS,
        "requirement_count": len(reqs),
        "developer_step_count": len(steps),
        "specific_step_ratio": specificity_ratio,
        "traceability_ratio": traceability_ratio,
        "uat_scenario_count": len(scenarios),
        "has_exception_handling": bool(td.exception_handling),
        "has_exception_uat": has_exception_uat,
        "has_field_mappings": bool(td.field_mapping),
        "has_process_flow": bool(td.process_flow),
        "open_question_count": len(draft.open_questions),
        "implementation_blocker_count": len(td.implementation_blockers),
        "source_count": len(draft.knowledge_sources),
        "generic_findings": generic_findings,
        "missing_details_hints": missing_details,
        "automated_issue_count": len(issues),
        "automated_issues": issues,
    }


def format_readiness_report(report: dict[str, Any]) -> str:
    """Compact deterministic readiness summary injected into the Reviewer prompt."""
    lines = [
        f"READINESS_PRECHECK: {report['readiness_assessment']} "
        f"(words={report['word_count']}/{report['word_budget']}, "
        f"reqs={report['requirement_count']}, steps={report['developer_step_count']} "
        f"[specificity={int(report['specific_step_ratio']*100)}%], "
        f"uat={report['uat_scenario_count']}, sources={report['source_count']}, "
        f"open_questions={report['open_question_count']})",
    ]
    if report["generic_findings"]:
        lines.append("Generic/vague developer steps flagged:")
        lines.extend(f"- {g}" for g in report["generic_findings"])
    if report["missing_details_hints"]:
        lines.append("Developer-readiness hints (verify against Evidence Pack; do NOT invent if absent):")
        lines.extend(f"- {h}" for h in report["missing_details_hints"])
    return "\n".join(lines)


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
