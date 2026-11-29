import logging

from google.adk.agents import LlmAgent, LoopAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import ToolContext

from .. import config
from ..callbacks import store_draft_json
from ..prompts import REFINER_INSTRUCTION, REVIEWER_INSTRUCTION
from ..schemas.fdd import FunctionalDesignDocument
from ..tools.fdd_checks import run_fdd_checks

logger = logging.getLogger(__name__)


def approve_fdd(tool_context: ToolContext) -> dict:
    """Call ONLY when the draft passes automated checks and has no accuracy issues.
    Ends the review loop."""
    logger.info("[ReviewLoop] >>> approve_fdd called. FDD draft approved by reviewer! Escalating to exit loop. <<<")
    tool_context.state["review_status"] = "approved"
    tool_context.actions.escalate = True
    return {"status": "approved"}


def log_reviewer_start(callback_context: CallbackContext):
    logger.info("[ReviewLoop:Reviewer] Starting review iteration on current draft...")
    return None


def log_reviewer_done(callback_context: CallbackContext):
    feedback = str(callback_context.state.get("review_feedback") or "").strip()
    if (
        "APPROVED" in feedback.upper()
        or not feedback
        or feedback.lower() in ("none", "null", "ok", "passed", "done", "no issues")
    ):
        logger.info("[ReviewLoop:Reviewer] Reviewer decided: APPROVED")
        callback_context.state["review_status"] = "approved"
    else:
        logger.info("[ReviewLoop:Reviewer] Reviewer generated critique/changes (%d chars)", len(feedback))
    return None



def log_refiner_start(callback_context: CallbackContext):
    logger.info("[ReviewLoop:Refiner] Applying critique fixes to update FDD draft...")
    return None


def after_refiner(callback_context: CallbackContext):
    store_draft_json(callback_context)
    logger.info("[ReviewLoop:Refiner] Revised draft saved in state")
    return None


reviewer_agent = LlmAgent(
    name="reviewer_agent",
    model=config.DRAFTER_MODEL,
    description="Checks the FDD draft against the context and the automated checks.",
    instruction=REVIEWER_INSTRUCTION,
    include_contents="none",
    tools=[run_fdd_checks, approve_fdd],
    output_key="review_feedback",
    before_agent_callback=log_reviewer_start,
    after_agent_callback=log_reviewer_done,
)

refiner_agent = LlmAgent(
    name="refiner_agent",
    model=config.DRAFTER_MODEL,
    description="Applies reviewer feedback to the FDD draft.",
    instruction=REFINER_INSTRUCTION,
    include_contents="none",
    output_schema=FunctionalDesignDocument,
    output_key="fdd_draft",
    before_agent_callback=log_refiner_start,
    after_agent_callback=after_refiner,
)

review_loop = LoopAgent(
    name="review_loop",
    sub_agents=[reviewer_agent, refiner_agent],
    max_iterations=config.MAX_REVIEW_ITERATIONS,
)
