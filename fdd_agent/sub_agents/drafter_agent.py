import logging

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext

from .. import config
from ..callbacks import store_draft_json
from ..prompts import DRAFTER_INSTRUCTION
from ..schemas.fdd import FunctionalDesignDocument
from ..tools.fdd_checks import load_draft, word_count
from ..tools.observability import estimate_tokens, log_stage_metrics

logger = logging.getLogger(__name__)


def log_drafter_start(callback_context: CallbackContext):
    task = callback_context.state.get("task_number") or "UNKNOWN"
    brief = str(callback_context.state.get("drafter_context_brief") or callback_context.state.get("context") or "")
    ev_pack = str(callback_context.state.get("drafter_evidence_pack") or "")
    handoff_metrics = callback_context.state.get("drafter_handoff_metrics") or {}
    total_in = len(brief) + len(ev_pack)
    log_stage_metrics(
        logger,
        "DrafterInput",
        {
            "task_number": task,
            "context_brief_chars": len(brief),
            "evidence_pack_chars": len(ev_pack),
            "requirements_supplied": handoff_metrics.get("requirements_supplied", 0),
            "source_references_supplied": handoff_metrics.get("source_references_supplied", 0),
            "evidence_items_supplied": handoff_metrics.get("evidence_items_supplied", 0),
            "input_token_estimate": estimate_tokens(total_in),
        },
    )
    return None


def after_drafter(callback_context: CallbackContext):
    store_draft_json(callback_context)
    task = callback_context.state.get("task_number") or "UNKNOWN"
    draft = callback_context.state.get("fdd_draft")
    draft_json = str(callback_context.state.get("fdd_draft_json") or "")

    req_count = step_count = scenarios_count = oq_count = words = 0
    try:
        parsed = load_draft(draft)
        req_count = len(parsed.functional_requirements)
        step_count = len(parsed.developer_steps)
        scenarios_count = len(parsed.testing_strategy_uat.test_scenarios)
        oq_count = len(parsed.open_questions)
        words = word_count(parsed)
    except Exception:  # noqa: BLE001
        if isinstance(draft, dict):
            req_count = len(draft.get("functional_requirements") or [])
            step_count = len(draft.get("developer_steps") or [])
            scenarios_count = len((draft.get("testing_strategy_uat") or {}).get("test_scenarios") or [])

    log_stage_metrics(
        logger,
        "Drafter",
        {
            "task_number": task,
            "generated_fdd_chars": len(draft_json),
            "generated_word_count": words,
            "word_budget": config.FDD_MAX_WORDS,
            "functional_requirements": req_count,
            "developer_steps": step_count,
            "uat_scenarios": scenarios_count,
            "open_questions": oq_count,
        },
    )
    return None


drafter_agent = LlmAgent(
    name="drafter_agent",
    model=config.DRAFTER_MODEL,
    description="Writes an evidence-grounded, developer-ready FDD draft as structured JSON.",
    instruction=DRAFTER_INSTRUCTION,
    include_contents="none",  # works cleanly from budgeted Context Brief + Evidence Pack in state
    output_schema=FunctionalDesignDocument,
    output_key="fdd_draft",
    before_agent_callback=log_drafter_start,
    after_agent_callback=after_drafter,
)
