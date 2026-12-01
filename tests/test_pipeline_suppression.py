"""Pipeline orchestration tests: JSON suppression, bounded review cycle, state reset."""

import pytest
from unittest.mock import patch

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.adk.sessions import Session
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.genai import types

from fdd_agent import config
from fdd_agent.agent import fdd_pipeline
from fdd_agent.callbacks import init_state
from fdd_agent.schemas.fdd import FunctionalDesignDocument
from fdd_agent.sub_agents.review_loop import is_approved
from tests.test_fdd_offline import SAMPLE

VALID = FunctionalDesignDocument.model_validate(SAMPLE)


def _broken_draft() -> FunctionalDesignDocument:
    d = VALID.model_copy(deep=True)
    d.functional_requirements[0].linked_test_scenario_id = "TS-99"  # breaks traceability
    return d


def _ctx(extra_state=None):
    state = {"task_number": "SCTASK0012345", "context": "CONTEXT_STATUS: READY\nok", "review_feedback": ""}
    state.update(extra_state or {})
    session = Session(id="s1", app_name="ba", user_id="u", state=state)
    return InvocationContext(
        session=session, invocation_id="inv-1", agent=fdd_pipeline, session_service=InMemorySessionService()
    )


def _install(draft_factory, reviewer_text, calls):
    """Patches LlmAgent.run_async; behaviour is selected by agent name."""

    async def fake_run(self, context):
        calls.append(self.name)
        if self.name == "drafter_agent":
            d = draft_factory()
            yield Event(author=self.name, invocation_id=context.invocation_id,
                        content=types.Content(role="model", parts=[types.Part(text=d.model_dump_json())]),
                        actions=EventActions(state_delta={"fdd_draft": d}))
        elif self.name == "reviewer_agent":
            yield Event(author=self.name, invocation_id=context.invocation_id,
                        content=types.Content(role="model", parts=[types.Part(text=reviewer_text)]),
                        actions=EventActions(state_delta={"review_feedback": reviewer_text}))
        elif self.name == "refiner_agent":
            yield Event(author=self.name, invocation_id=context.invocation_id,
                        content=types.Content(role="model", parts=[types.Part(text="{}")]),
                        actions=EventActions(state_delta={"fdd_draft": draft_factory()}))

    return patch.object(type(fdd_pipeline.sub_agents[0]), "run_async", fake_run)


async def _collect(ctx):
    return [e async for e in fdd_pipeline._run_async_impl(ctx)]


def _assert_clean(events):
    for ev in events:
        if ev.content and ev.content.parts:
            text = "".join(p.text or "" for p in ev.content.parts)
            assert "document_governance" not in text
        assert not (ev.actions and ev.actions.escalate)


@pytest.fixture(autouse=True)
def _no_gcs(monkeypatch):
    monkeypatch.setattr(config, "FDD_OUTPUT_BUCKET", "")
    monkeypatch.setattr(config, "KNOWLEDGE_GCS_BUCKET", "")


@pytest.mark.anyio
async def test_clean_draft_skips_refiner_and_renders():
    calls, ctx = [], _ctx()
    with _install(lambda: VALID, "APPROVED", calls):
        events = await _collect(ctx)
    assert calls == ["drafter_agent", "reviewer_agent"]
    assert ctx.session.state["review_status"] == "approved"
    assert ctx.session.state["review_readiness"] == "READY"
    assert ctx.session.state["drafter_context_brief"]
    assert ctx.session.state["drafter_evidence_pack"]
    assert ctx.session.state["readiness_report"]
    assert events[-1].author == "renderer_agent"
    assert "Ready" in events[-1].content.parts[0].text
    _assert_clean(events)


@pytest.mark.anyio
async def test_endless_critique_is_bounded_by_iteration_limit(monkeypatch):
    monkeypatch.setattr(config, "MAX_REVIEW_ITERATIONS", 2)
    calls, ctx = [], _ctx()
    with _install(_broken_draft, "1. fix everything", calls):
        events = await _collect(ctx)
    # draft + (review, refine) x2 + final review; reviewer never loops internally
    assert calls.count("refiner_agent") == 2
    assert calls.count("reviewer_agent") == 3
    assert ctx.session.state["review_status"] == "max_iterations_reached"
    assert events[-1].author == "renderer_agent"
    _assert_clean(events)


@pytest.mark.anyio
async def test_code_checks_override_reviewer_approval(monkeypatch):
    monkeypatch.setattr(config, "MAX_REVIEW_ITERATIONS", 1)
    calls, ctx = [], _ctx()
    seen = []
    with _install(_broken_draft, "APPROVED", calls) as _:
        real = type(fdd_pipeline.sub_agents[0]).run_async  # the patched fake

        async def spy(self, context):
            if self.name == "refiner_agent":
                seen.append(context.session.state["review_feedback"])
            async for e in real(self, context):
                yield e

        with patch.object(type(fdd_pipeline.sub_agents[0]), "run_async", spy):
            await _collect(ctx)
    assert calls.count("refiner_agent") == 1  # approval ignored while code checks fail
    assert "Automated check findings" in seen[0]



def test_is_approved_parsing():
    assert is_approved("APPROVED") and is_approved("  **Approved.** ") and is_approved("approved\n")
    assert not is_approved("1. not approved") and not is_approved("") and not is_approved(None)


def test_init_state_resets_review_state():
    class Ctx:
        state = {"review_status": "approved", "_fdd_checks_call_count": 7, "review_iteration": 3,
                 "validation_report": "x", "review_feedback": "old", "fdd_draft": "old"}

    c = Ctx()
    init_state(c)
    assert c.state["review_status"] is None and c.state["review_iteration"] is None
    assert c.state["_fdd_checks_call_count"] is None and c.state["fdd_draft"] is None
    assert c.state["review_feedback"] == "" and c.state["validation_report"] == "Not yet run."
