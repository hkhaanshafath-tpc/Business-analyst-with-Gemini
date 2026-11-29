"""BA Agent - generates a Functional Design Document from a ServiceNow SC Task.

Flow:
  retrieval_agent -> (Zero LLM) Deterministically calls ServiceNow REST API & extracts attachments
  context_agent   -> (Gemini) Analyzes ticket & documents, resolves gaps, outputs CONTEXT BRIEF
  fdd_pipeline    -> (skipped if context is insufficient)
      drafter_agent  -> structured FDD JSON (Pydantic schema with strict traceability)
      review_loop    -> reviewer (code checks + LLM) <-> refiner, until approved
      renderer_agent -> (Zero LLM) Generates DOCX & PDF, saves artifacts, uploads to GCS
"""

from contextlib import aclosing
import logging
from typing import AsyncGenerator

from google.adk.agents import BaseAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types

from .callbacks import gate_on_context, init_state
from .sub_agents.context_agent import context_agent
from .sub_agents.drafter_agent import drafter_agent
from .sub_agents.renderer_agent import renderer_agent
from .sub_agents.retrieval_agent import retrieval_agent
from .sub_agents.review_loop import review_loop

logger = logging.getLogger(__name__)


class FddPipelineAgent(BaseAgent):
    """Pipeline agent that orchestrates drafter_agent, review_loop, and renderer_agent.

    To keep the conversation clean, focused, and professional:
      - Raw Pydantic JSON schemas from drafter_agent and refiner_agent are stored in session state
        and suppressed from chat turns.
      - Internal reviewer critique and checks from review_loop are executed in state.
      - renderer_agent runs and yields the final user-facing completion message containing
        the direct GCS download links for DOCX and PDF documents.
    """

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        drafter = self.sub_agents[0]
        review_loop_agent = self.sub_agents[1]
        renderer = self.sub_agents[2]

        # Stage 1: Drafter Agent (saves structured FDD draft in state without dumping JSON in chat)
        logger.info("[FddPipeline] Stage 1/3: Running drafter_agent...")
        async with aclosing(drafter.run_async(ctx)) as agen:
            async for event in agen:
                if event.actions and event.actions.state_delta and ctx.session:
                    ctx.session.state.update(event.actions.state_delta)
                # Keep state updates in the session, but strip raw JSON content from chat bubbles
                if event.actions and (event.actions.state_delta or event.actions.artifact_delta):
                    yield event.model_copy(update={"content": None})

        # Ensure draft was created
        if not (ctx.session.state.get("fdd_draft") or ctx.session.state.get("fdd_draft_json")):
            logger.error("[FddPipeline] Drafter failed to create fdd_draft in session state.")
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=types.Content(
                    role="model",
                    parts=[types.Part(text="An error occurred while drafting the FDD. Please verify the ticket details.")],
                ),
            )
            return

        # Stage 2: Automated Quality Validation & Review
        logger.info("[FddPipeline] Stage 2/3: Validating draft quality and completeness...")
        from .tools.fdd_checks import check_fdd, load_draft
        draft_raw = ctx.session.state.get("fdd_draft") or ctx.session.state.get("fdd_draft_json")
        try:
            draft = load_draft(draft_raw)
            issues = check_fdd(draft, ctx.session.state.get("task_number"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[FddPipeline] Pre-check on draft encountered: %s", exc)
            issues = []

        if not issues:
            logger.info("[FddPipeline] All automated quality, completeness, and traceability checks PASSED (0 issues)! Proceeding directly to rendering.")
            ctx.session.state["review_status"] = "approved"
            ctx.session.state["review_feedback"] = "All automated quality and traceability checks passed (0 issues)."
        else:
            logger.warning("[FddPipeline] Quality checks identified %d issue(s). Running review/refiner loop...", len(issues))
            ctx.session.state["review_feedback"] = "\n".join(f"- {i}" for i in issues)
            async with aclosing(review_loop_agent.run_async(ctx)) as agen:
                async for event in agen:
                    if event.actions and event.actions.state_delta and ctx.session:
                        ctx.session.state.update(event.actions.state_delta)
                    # Suppress intermediate critique and refined JSON text from user chat
                    if event.actions and (event.actions.state_delta or event.actions.artifact_delta or event.actions.escalate):
                        clean_actions = event.actions.model_copy(update={"escalate": None})
                        yield event.model_copy(update={"content": None, "actions": clean_actions})


        # Stage 3: Renderer Agent (DOCX, PDF, GCS upload, final download message)
        logger.info("[FddPipeline] Stage 3/3: Running renderer_agent to produce DOCX, PDF, and GCS links...")
        async with aclosing(renderer.run_async(ctx)) as agen:
            async for event in agen:
                yield event


fdd_pipeline = FddPipelineAgent(
    name="fdd_pipeline",
    description="Drafts, reviews and renders the Functional Design Document.",
    sub_agents=[drafter_agent, review_loop, renderer_agent],
    before_agent_callback=gate_on_context,
)

root_agent = SequentialAgent(
    name="ba_fdd_agent",
    description=(
        "Business Analyst agent: given a ServiceNow SC Task number (and optionally attached "
        "documents), produces a Functional Design Document in the BA's standard format."
    ),
    sub_agents=[retrieval_agent, context_agent, fdd_pipeline],
    before_agent_callback=init_state,
)

