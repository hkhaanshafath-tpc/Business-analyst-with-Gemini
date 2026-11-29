import logging

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext

from .. import config
from ..callbacks import store_draft_json
from ..prompts import DRAFTER_INSTRUCTION
from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)


def log_drafter_start(callback_context: CallbackContext):
    task = callback_context.state.get("task_number") or "UNKNOWN"
    logger.info("[DrafterAgent] Generating initial FDD draft for %s according to Pydantic schema...", task)
    return None


def after_drafter(callback_context: CallbackContext):
    store_draft_json(callback_context)
    draft = callback_context.state.get("fdd_draft")
    if isinstance(draft, dict):
        req_count = len(draft.get("functional_requirements") or [])
        scenarios_count = len((draft.get("testing_strategy_uat") or {}).get("test_scenarios") or [])
    else:
        req_count = len(getattr(draft, "functional_requirements", []) or [])
        scenarios_count = len(getattr(getattr(draft, "testing_strategy_uat", None), "test_scenarios", []) or [])
    logger.info(
        "[DrafterAgent] Initial FDD draft generated with %d functional requirement(s) and %d test scenario(s)",
        req_count,
        scenarios_count,
    )

    return None


drafter_agent = LlmAgent(
    name="drafter_agent",
    model=config.DRAFTER_MODEL,
    description="Writes the first FDD draft as structured JSON from the context brief.",
    instruction=DRAFTER_INSTRUCTION,
    include_contents="none",  # works only from the context brief in state
    output_schema=FunctionalDesignDocument,
    output_key="fdd_draft",
    before_agent_callback=log_drafter_start,
    after_agent_callback=after_drafter,
)
