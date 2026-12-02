"""Deterministic (code-based) quality, redundancy, and developer-readiness checks on the FDD draft.

Evaluates:
  * Schema validity & completeness
  * Bidirectional traceability (FR <-> UAT, FR <-> Developer Steps, source traceability)
  * Generic / vague developer-step anti-pattern detection
  * Intelligent content-level redundancy detection & safe deduplication
  * Controlled content reduction (priority-preserving) for strict 5-page hard cap
  * Filler text & ServiceNow record numbers mistakenly placed in knowledge_sources
  * Gap transparency (TBC items backed by open_questions)
  * Strict word budget enforcement (`config.FDD_MAX_WORDS` = 2,200)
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
OPTIONAL_STRING_LEAVES = {"trigger_or_condition", "expected_behaviour", "preconditions", "page_or_slide", "document_status"}

_STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "by", "from", "be", "have",
    "has", "had", "do", "does", "did", "will", "should", "must", "can", "into", "per",
    "via", "using", "based", "when", "where", "which", "their", "these", "those",
}

_INTRO_BOILERPLATE_RE = re.compile(
    r"^\s*(?:this\s+(?:functional\s+design\s+)?document\s+(?:describes|outlines|defines|provides)|"
    r"the\s+purpose\s+of\s+this\s+(?:functional\s+design\s+)?document\s+is\s+to)\b[^.!?\n]*[.!?]?\s*",
    re.IGNORECASE,
)

# Anti-pattern phrases that indicate vague, non-developer-ready boilerplate when no concrete specifics exist
GENERIC_STEP_PATTERNS = [
    re.compile(r"\b(?:configure|set\s*up|setup)\s+(?:the\s+)?(?:relevant|required|necessary)?\s*(?:integration|interface)?\s*mappings?\b", re.IGNORECASE),
    re.compile(r"\b(?:configure|set\s*up|setup)\s+(?:the\s+)?necessary\s+system\s+components?\b", re.IGNORECASE),
    re.compile(r"\bensure\s+(?:the\s+)?(?:appropriate|proper)\s+integration\b", re.IGNORECASE),
    re.compile(r"\bupdate\s+(?:the\s+)?system\s+mappings?\b", re.IGNORECASE),
    re.compile(r"\bimplement\s+(?:the\s+)?(?:relevant\s+)?business\s+logic\b", re.IGNORECASE),
    re.compile(r"\bconfigure\s+(?:the\s+)?routing\b", re.IGNORECASE),
    re.compile(r"\bvalidate\s+(?:the\s+)?(?:data|process)\b", re.IGNORECASE),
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
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text or "") if len(s.split()) >= 8]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def _containment(shorter_or_a: str, longer_or_b: str, min_tokens: int = 6) -> float:
    """Fraction of `shorter_or_a`'s content tokens contained in `longer_or_b`."""
    ta = _content_tokens(shorter_or_a)
    tb = _content_tokens(longer_or_b)
    if len(ta) < min_tokens or not tb:
        return 0.0
    return len(ta & tb) / len(ta)


def _trim_sentences(text: str, max_sentences: int = 2, max_chars: int = 260) -> str:
    cleaned = _INTRO_BOILERPLATE_RE.sub("", (text or "").strip()).strip()
    if not cleaned:
        return (text or "").strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    out = " ".join(sents[:max_sentences]).strip()
    if len(out) > max_chars:
        cut = out[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:")
        out = cut + ("." if not cut.endswith(".") else "")
    return out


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


def find_redundancies(draft: FunctionalDesignDocument) -> list[str]:
    """Detect high-overlap cross-section repetition while preserving distinct functional/implementation/UAT roles."""
    findings: list[str] = []
    td = draft.technical_details

    # 1. Change Overview repeated in Desired State
    if _containment(draft.current_vs_desired.desired_state, draft.change_description.summary, min_tokens=8) >= 0.78:
        findings.append(
            "Redundancy: current_vs_desired.desired_state largely repeats change_description.summary."
        )

    # 2. Functional Requirement restated verbatim in Developer Step
    fr_map = {r.req_id: f"{r.title} {r.description}" for r in draft.functional_requirements}
    for st in draft.developer_steps:
        step_txt = f"{st.action} {st.details}"
        for rid in st.linked_req_ids:
            fr_txt = fr_map.get(rid, "")
            if fr_txt and _containment(step_txt, fr_txt, min_tokens=8) >= 0.85:
                findings.append(
                    f"Redundancy: developer_steps Step {st.step_no} restates {rid} instead of giving implementation instructions."
                )

    # 3. Developer Steps repeated verbatim inside Technical Design bullet lists
    step_blobs = [f"{st.component} {st.action} {st.details}" for st in draft.developer_steps]
    for field_name in (
        "system_configuration_changes",
        "data_changes",
        "integration_changes",
        "reporting_logic_changes",
        "notifications_and_outputs",
    ):
        for idx, item in enumerate(getattr(td, field_name) or []):
            if any(_containment(item, sb, min_tokens=6) >= 0.82 for sb in step_blobs):
                findings.append(
                    f"Redundancy: technical_details.{field_name}[{idx}] duplicates an existing developer step."
                )

    # 4. Field Mapping repeated in Reporting Logic narrative
    if td.field_mapping and td.reporting_logic_changes:
        mapping_blob = " ".join(
            f"{m.source_system} {m.source_field} {m.target_system} {m.target_field} {m.transformation_rule}"
            for m in td.field_mapping
        )
        for idx, item in enumerate(td.reporting_logic_changes):
            low = item.lower()
            explicit_pair = any(
                m.source_field.lower() in low and m.target_field.lower() in low
                for m in td.field_mapping
                if m.source_field.strip() and m.target_field.strip()
            )
            if _containment(item, mapping_blob, min_tokens=5) >= 0.72 or (
                explicit_pair and _containment(item, mapping_blob, min_tokens=4) >= 0.60
            ):
                findings.append(
                    f"Redundancy: technical_details.reporting_logic_changes[{idx}] repeats the Field Mapping table."
                )

    # 5. Duplicate items across Dependencies / Assumptions / Open Questions
    dep_assump = [(f"technical_dependencies[{i}]", x) for i, x in enumerate(td.technical_dependencies)] + [
        (f"assumptions[{i}]", x) for i, x in enumerate(td.assumptions)
    ]
    for path, item in dep_assump:
        norm_item = _norm(item)
        if any(
            (norm_item and norm_item == _norm(oq)) or _containment(item, oq, min_tokens=4) >= 0.78
            for oq in draft.open_questions
        ):
            findings.append(
                f"Redundancy: technical_details.{path} duplicates an item already in open_questions."
            )

    return findings


def deduplicate_fdd(draft: FunctionalDesignDocument) -> tuple[FunctionalDesignDocument, list[str]]:
    """Safely remove duplicate bullets, boilerplate intro text, and verbatim Technical Design
    restatements of Developer Steps / Field Mappings without losing unique technical facts."""
    cleaned = draft.model_copy(deep=True)
    removed: list[str] = []
    td = cleaned.technical_details

    # Strip generic intro boilerplate from Change Overview if present
    new_summary = _INTRO_BOILERPLATE_RE.sub("", cleaned.change_description.summary).strip()
    if new_summary and new_summary != cleaned.change_description.summary:
        cleaned.change_description.summary = new_summary
        removed.append("Stripped generic introductory phrasing from change_description.summary.")

    # Helper to dedupe a list preserving order
    def _dedupe_list(items: list[str], label: str) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for it in items:
            key = _norm(it)
            if not key or key in seen:
                if key:
                    removed.append(f"Removed duplicate item in {label}.")
                continue
            seen.add(key)
            out.append(it.strip())
        return out

    cleaned.change_description.in_scope = _dedupe_list(cleaned.change_description.in_scope, "in_scope")
    cleaned.change_description.out_of_scope = _dedupe_list(cleaned.change_description.out_of_scope, "out_of_scope")
    cleaned.open_questions = _dedupe_list(cleaned.open_questions, "open_questions")
    td.technical_dependencies = _dedupe_list(td.technical_dependencies, "technical_dependencies")
    td.assumptions = _dedupe_list(td.assumptions, "assumptions")
    td.implementation_blockers = _dedupe_list(td.implementation_blockers, "implementation_blockers")
    td.process_flow = _dedupe_list(td.process_flow, "process_flow")
    td.exception_handling = _dedupe_list(td.exception_handling, "exception_handling")

    # Drop gaps already stated verbatim in current_state
    kept_gaps: list[str] = []
    for g in _dedupe_list(cleaned.current_vs_desired.gaps, "gaps"):
        if _containment(g, cleaned.current_vs_desired.current_state, min_tokens=5) >= 0.85:
            removed.append("Removed gap bullet already stated in current_state.")
        else:
            kept_gaps.append(g)
    cleaned.current_vs_desired.gaps = kept_gaps

    # Drop Technical Design bullets that merely restate Developer Steps or Field Mappings verbatim
    step_blobs = [f"{st.component} {st.action} {st.details}" for st in cleaned.developer_steps]
    mapping_blob = " ".join(
        f"{m.source_system} {m.source_field} {m.target_system} {m.target_field} {m.transformation_rule}"
        for m in td.field_mapping
    )

    for attr in (
        "system_configuration_changes",
        "data_changes",
        "integration_changes",
        "reporting_logic_changes",
        "notifications_and_outputs",
    ):
        kept: list[str] = []
        for item in _dedupe_list(getattr(td, attr) or [], attr):
            is_step_dup = any(_containment(item, sb, min_tokens=6) >= 0.80 for sb in step_blobs)
            low_it = item.lower()
            explicit_pair = any(
                m.source_field.lower() in low_it and m.target_field.lower() in low_it
                for m in td.field_mapping
                if m.source_field.strip() and m.target_field.strip()
            )
            is_map_dup = (
                attr in ("reporting_logic_changes", "data_changes")
                and bool(mapping_blob)
                and (
                    _containment(item, mapping_blob, min_tokens=5) >= 0.72
                    or (explicit_pair and _containment(item, mapping_blob, min_tokens=4) >= 0.60)
                )
            )
            if is_step_dup or is_map_dup:
                removed.append(f"Removed redundant {attr} bullet already covered in Developer Steps / Field Mapping.")
            else:
                kept.append(item)
        setattr(td, attr, kept)

    # Avoid duplicating Open Questions / Blockers inside confirmed Dependencies or Assumptions
    oq_and_blockers = cleaned.open_questions + td.implementation_blockers
    if oq_and_blockers:
        oq_norms = {_norm(oq) for oq in oq_and_blockers if _norm(oq)}
        td.technical_dependencies = [
            d for d in td.technical_dependencies
            if _norm(d) not in oq_norms and not any(_containment(d, oq, min_tokens=4) >= 0.78 for oq in oq_and_blockers)
        ]
        td.assumptions = [
            a for a in td.assumptions
            if _norm(a) not in oq_norms and not any(_containment(a, oq, min_tokens=4) >= 0.78 for oq in oq_and_blockers)
        ]

    # Dedupe notifications already stated inside reporting_logic_changes
    if td.reporting_logic_changes and td.notifications_and_outputs:
        rep_blob = " ".join(td.reporting_logic_changes)
        td.notifications_and_outputs = [
            n for n in td.notifications_and_outputs
            if _containment(n, rep_blob, min_tokens=5) < 0.80
        ]

    return cleaned, removed


def reduce_fdd_for_page_cap(
    draft: FunctionalDesignDocument,
    reduction_level: int = 1,
) -> tuple[FunctionalDesignDocument, list[str]]:
    """Priority-preserving controlled content reduction when the rendered document still exceeds 5 pages.

    Protects (never deletes): Functional Requirements, Developer Steps, Business Rules,
    Field Mappings, Exception Handling, Open Questions, and UAT Scenarios.
    Trims lower-priority repetitive/overview prose first.
    """
    reduced, notes = deduplicate_fdd(draft)
    td = reduced.technical_details

    # Pass 1: Condense overview/current/desired prose & drop overlapping scope / technical prose
    fr_blob = " ".join(f"{r.title} {r.description} {r.business_rule}" for r in reduced.functional_requirements)
    step_blobs = [f"{st.component} {st.action} {st.details}" for st in reduced.developer_steps]

    orig_sum = reduced.change_description.summary
    reduced.change_description.summary = _trim_sentences(orig_sum, max_sentences=2, max_chars=240)
    if reduced.change_description.summary != orig_sum:
        notes.append("Condensed Change Overview narrative to 2 crisp sentences.")

    reduced.current_vs_desired.current_state = _trim_sentences(
        reduced.current_vs_desired.current_state, max_sentences=2, max_chars=220
    )
    reduced.current_vs_desired.desired_state = _trim_sentences(
        reduced.current_vs_desired.desired_state, max_sentences=2, max_chars=200
    )

    # Drop in_scope items already explicitly captured by FRs
    kept_scope = [
        item for item in reduced.change_description.in_scope
        if _containment(item, fr_blob, min_tokens=4) < 0.70
    ]
    if len(kept_scope) < len(reduced.change_description.in_scope):
        notes.append("Removed in_scope bullets already covered by Functional Requirements.")
        reduced.change_description.in_scope = kept_scope

    # Drop gaps already represented in current_state or FRs
    kept_gaps = [
        g for g in reduced.current_vs_desired.gaps
        if _containment(g, f"{reduced.current_vs_desired.current_state} {fr_blob}", min_tokens=4) < 0.68
    ]
    if len(kept_gaps) < len(reduced.current_vs_desired.gaps):
        notes.append("Removed redundant Current State gap bullets.")
        reduced.current_vs_desired.gaps = kept_gaps

    # Trim Technical Design prose bullets overlapping Developer Steps at 0.65 threshold
    overlap_thresh = 0.65 if reduction_level == 1 else 0.55
    for attr in (
        "system_configuration_changes",
        "data_changes",
        "integration_changes",
        "reporting_logic_changes",
        "notifications_and_outputs",
    ):
        before = getattr(td, attr) or []
        after = [
            it for it in before
            if not any(_containment(it, sb, min_tokens=5) >= overlap_thresh for sb in step_blobs)
        ]
        if len(after) < len(before):
            notes.append(f"Trimmed {len(before) - len(after)} overlapping bullet(s) in {attr}.")
            setattr(td, attr, after)

    if reduction_level >= 2:
        # Pass 2: Tighten scope, gaps, and source reference descriptions while keeping all technical specifics
        reduced.change_description.in_scope = reduced.change_description.in_scope[:3]
        reduced.current_vs_desired.gaps = []
        for k in reduced.knowledge_sources:
            if len(k.used_for) > 55:
                k.used_for = k.used_for[:52].rsplit(" ", 1)[0]
        # Remove optional trigger/expected_behaviour if already contained in description
        for r in reduced.functional_requirements:
            if r.trigger_or_condition and _containment(r.trigger_or_condition, r.description, min_tokens=3) >= 0.75:
                r.trigger_or_condition = ""
            if r.expected_behaviour and _containment(r.expected_behaviour, r.description, min_tokens=3) >= 0.75:
                r.expected_behaviour = ""
        notes.append("Applied level-2 controlled reduction to overview/metadata while preserving requirements, steps, mappings, and UAT.")

    return reduced, notes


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
    issues.extend(find_redundancies(draft))

    # Sources: files/folders only, never record numbers
    for k in draft.knowledge_sources:
        if RECORD_NUMBER_RE.search(k.file_or_folder):
            issues.append(
                f"knowledge_sources lists a ServiceNow record ('{k.file_or_folder}'). "
                "List only company files/folders that were actually used."
            )

    if tbc_count and not draft.open_questions:
        issues.append(f"{tbc_count} 'TBC' items found but open_questions is empty - list each one.")

    # Length budget (strictly preserved at config.FDD_MAX_WORDS = 2200, hard max 5 pages)
    words = word_count(draft)
    if words > config.FDD_MAX_WORDS:
        issues.append(
            f"Too long: {words} words (budget {config.FDD_MAX_WORDS}, hard cap {config.FDD_HARD_MAX_PAGES} pages). "
            "Cut repetition and generic text; keep specific, developer-relevant detail."
        )
    return issues


def evaluate_developer_readiness(
    draft: FunctionalDesignDocument,
    expected_task_number: str | None = None,
) -> dict[str, Any]:
    """Produce a structured deterministic developer-readiness & redundancy assessment."""
    issues = check_fdd(draft, expected_task_number)
    generic_findings = find_generic_steps(draft)
    redundancy_findings = find_redundancies(draft)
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
        "redundancy_findings": redundancy_findings,
        "missing_details_hints": missing_details,
        "automated_issue_count": len(issues),
        "automated_issues": issues,
    }


def format_readiness_report(report: dict[str, Any]) -> str:
    """Compact deterministic readiness summary injected into the Reviewer prompt."""
    lines = [
        f"READINESS_PRECHECK: {report['readiness_assessment']} "
        f"(words={report['word_count']}/{report['word_budget']}, hard_page_cap={config.FDD_HARD_MAX_PAGES}, "
        f"reqs={report['requirement_count']}, steps={report['developer_step_count']} "
        f"[specificity={int(report['specific_step_ratio']*100)}%], "
        f"redundancies={len(report.get('redundancy_findings') or [])}, "
        f"uat={report['uat_scenario_count']}, sources={report['source_count']}, "
        f"open_questions={report['open_question_count']})",
    ]
    if report["generic_findings"]:
        lines.append("Generic/vague developer steps flagged:")
        lines.extend(f"- {g}" for g in report["generic_findings"])
    if report.get("redundancy_findings"):
        lines.append("Cross-section redundancies flagged:")
        lines.extend(f"- {r}" for r in report["redundancy_findings"])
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
