"""BA Agent - generates a Functional Design Document from a ServiceNow SC Task.

Flow:
  retrieval_agent -> (Zero LLM) Deterministically calls ServiceNow REST API & extracts attachments
  context_agent   -> (Gemini) Analyzes ticket & documents, resolves gaps, outputs CONTEXT BRIEF
  fdd_pipeline    -> (skipped if context is insufficient)
      drafter_agent  -> structured FDD JSON (Pydantic schema with strict traceability)
      review cycle   -> orchestrated in Python (bounded):
                          validate (code) -> reviewer (LLM, no tools) -> refiner (LLM) -> re-validate
                        exits on approval or when MAX_REVIEW_ITERATIONS refinement rounds are used
      renderer_agent -> (Zero LLM) Generates DOCX & PDF, saves artifacts, uploads to GCS
"""

from contextlib import aclosing
import logging
from typing import AsyncGenerator

from google.adk.agents import BaseAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types

from . import config
from .callbacks import gate_on_context, init_state
from .sub_agents.context_agent import context_agent
from .sub_agents.drafter_agent import drafter_agent
from .sub_agents.renderer_agent import renderer_agent
from .sub_agents.retrieval_agent import retrieval_agent
from .sub_agents.review_loop import is_approved, refiner_agent, reviewer_agent
from .tools.fdd_checks import format_validation_report, validate_draft

logger = logging.getLogger(__name__)


class FddPipelineAgent(BaseAgent):
    """Deterministic orchestrator: draft -> bounded review/refine cycle -> render.

    * Raw Pydantic JSON from the drafter/refiner and the reviewer critique are kept in
      session state and hidden from the chat (only state deltas are forwarded).
    * The review cycle is a plain Python loop with a hard iteration cap. Termination
      does not depend on tool calls, `escalate`, or the LLM emitting a magic word, so it
      behaves identically in the ADK playground, Agent Engine and the Model Router.
    * Every state change is emitted as an Event state_delta (not only mutated in place),
      so it is persisted by whichever session service the host uses.
    """

    # sub_agents = [drafter, reviewer, refiner, renderer]

    @staticmethod
    def _state_event(ctx: InvocationContext, author: str, delta: dict) -> Event:
        ctx.session.state.update(delta)
        return Event(author=author, invocation_id=ctx.invocation_id, actions=EventActions(state_delta=delta))

    async def _run_hidden(self, agent: BaseAgent, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        """Runs a sub-agent, forwarding only state/artifact changes (never chat text,
        never `escalate`)."""
        async with aclosing(agent.run_async(ctx)) as agen:
            async for event in agen:
                actions = event.actions
                if actions and actions.state_delta:
                    ctx.session.state.update(actions.state_delta)
                if actions and (actions.state_delta or actions.artifact_delta):
                    clean = actions.model_copy(update={"escalate": None})
                    yield event.model_copy(update={"content": None, "actions": clean})

    def _validate(self, ctx: InvocationContext) -> tuple[list[str], dict]:
        """Runs deterministic checks; returns (issues, state_delta for prompts)."""
        state = ctx.session.state
        raw = state.get("fdd_draft") or state.get("fdd_draft_json")
        draft, issues = validate_draft(raw, state.get("task_number"))
        delta = {
            "validation_report": format_validation_report(issues),
            "validation_issue_count": len(issues),
        }
        if draft is not None:
            delta["fdd_draft_json"] = draft.model_dump_json(indent=1)
        return issues, delta

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        drafter, reviewer, refiner, renderer = self.sub_agents
        state = ctx.session.state
        max_rounds = max(0, config.MAX_REVIEW_ITERATIONS)

        # ---- Stage 1: draft ------------------------------------------------------
        logger.info("[FddPipeline] Stage 1/3: drafter_agent")
        async for ev in self._run_hidden(drafter, ctx):
            yield ev

        if not (state.get("fdd_draft") or state.get("fdd_draft_json")):
            logger.error("[FddPipeline] Drafter produced no draft.")
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=types.Content(
                    role="model",
                    parts=[types.Part(text="An error occurred while drafting the FDD. Please verify the ticket details.")],
                ),
            )
            return

        # ---- Stage 2: bounded validate -> review -> refine cycle ----------------
        logger.info("[FddPipeline] Stage 2/3: review cycle (max %d refinement round(s))", max_rounds)
        rounds_used = 0
        status = "max_iterations_reached"
        while True:
            issues, delta = self._validate(ctx)
            delta["review_iteration"] = rounds_used + 1
            yield self._state_event(ctx, self.name, delta)
            logger.info("[FddPipeline] Validation round %d: %d issue(s)", rounds_used + 1, len(issues))

            try:
                async for ev in self._run_hidden(reviewer, ctx):
                    yield ev
            except Exception as exc:  # noqa: BLE001
                logger.exception("[FddPipeline] Reviewer failed (%s); continuing with current draft.", exc)
                status = "review_error"
                break

            feedback = str(state.get("review_feedback") or "").strip()
            approved = is_approved(feedback) or (not feedback and not issues)

            if approved and not issues:
                status = "approved"
                logger.info("[FddPipeline] Draft approved after %d refinement round(s).", rounds_used)
                break
            if rounds_used >= max_rounds:
                status = "max_iterations_reached"
                logger.warning("[FddPipeline] Iteration limit reached with %d open issue(s); rendering as is.", len(issues))
                break

            # Reviewer approved but code checks disagree (or vice versa): code findings win.
            merged = "" if is_approved(feedback) else feedback
            if issues:
                merged = (merged + "\n\nAutomated check findings:\n" if merged else "Automated check findings:\n") + \
                    "\n".join(f"- {i}" for i in issues)
            yield self._state_event(ctx, self.name, {"review_feedback": merged})

            rounds_used += 1
            try:
                async for ev in self._run_hidden(refiner, ctx):
                    yield ev
            except Exception as exc:  # noqa: BLE001
                logger.exception("[FddPipeline] Refiner failed (%s); keeping previous draft.", exc)
                status = "refine_error"
                break

        yield self._state_event(ctx, self.name, {"review_status": status})

        # ---- Stage 3: render -----------------------------------------------------
        logger.info("[FddPipeline] Stage 3/3: renderer_agent (review status: %s)", status)
        async with aclosing(renderer.run_async(ctx)) as agen:
            async for event in agen:
                yield event


fdd_pipeline = FddPipelineAgent(
    name="fdd_pipeline",
    description="Drafts, reviews and renders the Functional Design Document.",
    sub_agents=[drafter_agent, reviewer_agent, refiner_agent, renderer_agent],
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
