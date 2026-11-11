"""BA Agent - generates a Functional Design Document from a ServiceNow SC Task.

Flow:
  retrieval_agent -> (Zero LLM) Deterministically calls ServiceNow REST API & extracts attachments
  context_agent   -> (Gemini) Analyzes ticket & documents, resolves gaps, outputs CONTEXT BRIEF
  fdd_pipeline    -> (skipped if context is insufficient)
      drafter_agent  -> structured FDD JSON (Pydantic schema with strict traceability)
      review_loop    -> reviewer (code checks + LLM) <-> refiner, until approved
      renderer_agent -> (Zero LLM) Generates DOCX & PDF, saves artifacts, uploads to GCS
"""

from google.adk.agents import SequentialAgent

from .callbacks import gate_on_context, init_state
from .sub_agents.context_agent import context_agent
from .sub_agents.drafter_agent import drafter_agent
from .sub_agents.renderer_agent import renderer_agent
from .sub_agents.retrieval_agent import retrieval_agent
from .sub_agents.review_loop import review_loop

fdd_pipeline = SequentialAgent(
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
