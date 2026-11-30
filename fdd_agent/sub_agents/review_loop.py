"""Reviewer and Refiner agents.

Both are plain single-shot LLM agents with NO tools. The review cycle itself
(validate -> review -> refine -> re-validate, with a hard iteration limit) is
orchestrated deterministically in Python by `FddPipelineAgent` (see agent.py), so
termination never depends on the model calling a tool, returning a magic word, or
on `escalate` semantics that differ between execution environments.
"""

import logging
import re

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext

from .. import config
from ..callbacks import store_draft_json
from ..prompts import REFINER_INSTRUCTION, REVIEWER_INSTRUCTION
from ..schemas.fdd import FunctionalDesignDocument

logger = logging.getLogger(__name__)

_APPROVED_RE = re.compile(r"^\W*approved\b", re.IGNORECASE)


def is_approved(feedback: str | None) -> bool:
    """True when the reviewer's reply is an approval (starts with the word APPROVED)."""
    return bool(_APPROVED_RE.match(str(feedback or "").strip()))


def log_reviewer_start(callback_context: CallbackContext):
    logger.info(
        "[ReviewLoop:Reviewer] Reviewing draft (round %s)...",
        callback_context.state.get("review_iteration", "?"),
    )
    return None


def log_reviewer_done(callback_context: CallbackContext):
    feedback = str(callback_context.state.get("review_feedback") or "").strip()
    if is_approved(feedback):
        logger.info("[ReviewLoop:Reviewer] Reviewer decision: APPROVED")
    else:
        logger.info("[ReviewLoop:Reviewer] Reviewer critique (%d chars)", len(feedback))
    return None


def log_refiner_start(callback_context: CallbackContext):
    logger.info("[ReviewLoop:Refiner] Applying review feedback to the FDD draft...")
    return None


def after_refiner(callback_context: CallbackContext):
    store_draft_json(callback_context)
    logger.info("[ReviewLoop:Refiner] Revised draft saved in state")
    return None


reviewer_agent = LlmAgent(
    name="reviewer_agent",
    model=config.DRAFTER_MODEL,
    description="Critiques the FDD draft against the context and the automated validation report.",
    instruction=REVIEWER_INSTRUCTION,
    include_contents="none",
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
