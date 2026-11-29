"""Test that FddPipelineAgent suppresses intermediate JSON output and yields the final renderer message."""

import pytest
from unittest.mock import patch

from google.adk.events import Event, EventActions
from google.adk.sessions import Session
from google.adk.agents.invocation_context import InvocationContext
from google.genai import types

from fdd_agent.agent import fdd_pipeline
from fdd_agent.schemas.fdd import FunctionalDesignDocument
from tests.test_fdd_offline import SAMPLE


@pytest.mark.anyio
async def test_fdd_pipeline_suppresses_raw_json_and_yields_ready_message():
    # 1. Setup mock session state with READY context
    session = Session(
        id="test-session-123",
        app_name="ba_agent",
        user_id="test_user",
        state={
            "task_number": "SCTASK0012345",
            "context": "CONTEXT_STATUS: READY\nTicket details verified.",
        },
    )

    from google.adk.sessions.in_memory_session_service import InMemorySessionService
    session_service = InMemorySessionService()

    ctx = InvocationContext(
        session=session,
        invocation_id="inv-001",
        agent=fdd_pipeline,
        session_service=session_service,
    )


    valid_fdd_obj = FunctionalDesignDocument.model_validate(SAMPLE)

    from google.adk.agents import BaseAgent

    async def mock_drafter_run(self, context):
        json_str = valid_fdd_obj.model_dump_json()
        yield Event(
            author="drafter_agent",
            invocation_id=context.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text=json_str)]),
            actions=EventActions(state_delta={"fdd_draft": valid_fdd_obj}),
        )

    async def mock_review_loop_run(self, context):
        yield Event(
            author="review_loop",
            invocation_id=context.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text="Automated checks passed. APPROVED.")]),
            actions=EventActions(state_delta={"review_status": "approved"}, escalate=True),
        )

    drafter = fdd_pipeline.sub_agents[0]
    review_loop = fdd_pipeline.sub_agents[1]

    # Use monkeypatch or patch on the classes
    with patch.object(type(drafter), "run_async", mock_drafter_run), \
         patch.object(type(review_loop), "run_async", mock_review_loop_run):


        yielded_events = []
        async for event in fdd_pipeline._run_async_impl(ctx):
            yielded_events.append(event)


    # Check 1: We must have received events
    assert len(yielded_events) >= 1

    # Check 2: No yielded event should contain raw JSON schema in its content text
    for ev in yielded_events:
        if ev.content and ev.content.parts:
            text = "".join(p.text or "" for p in ev.content.parts)
            assert "document_governance" not in text, "Raw JSON leaked into event content!"
            assert "functional_requirements" not in text, "Raw JSON leaked into event content!"

    # Check 3: The final event should be from renderer_agent containing the ready message
    final_event = yielded_events[-1]
    assert final_event.author == "renderer_agent"
    final_text = "".join(p.text or "" for p in final_event.content.parts)
    assert "Your Functional Design Document (FDD) is Ready!" in final_text
    assert "SCTASK0012345" in final_text
    assert "Word Document (DOCX)" in final_text
