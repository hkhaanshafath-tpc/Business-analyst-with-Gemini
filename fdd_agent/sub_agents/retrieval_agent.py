"""Deterministic step (Zero LLM): extracts task number, calls ServiceNow REST API,
downloads attachments, extracts text, and stores raw data in session state.
"""

import asyncio
import json
import logging
import re
from typing import AsyncGenerator

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types

from ..tools.servicenow import TASK_NUMBER_RE, get_servicenow_task

logger = logging.getLogger(__name__)

TASK_SEARCH_RE = re.compile(r"\b([A-Za-z]{2,10}\d{5,})\b")


class TaskRetrievalAgent(BaseAgent):
    """Deterministic retrieval agent that fetches ticket data directly via Python
    before any LLM is invoked, saving latency, token cost, and preventing hallucination.
    """

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        state = ctx.session.state

        # 1. Identify task number from state or user message
        task_number = state.get("task_number")
        if not task_number:
            for event in reversed(ctx.session.events or []):
                if event.author in ("user", "human") and event.content:
                    for part in event.content.parts or []:
                        text = getattr(part, "text", "") or ""
                        match = TASK_SEARCH_RE.search(text)
                        if match:
                            task_number = match.group(1).upper()
                            break
                if task_number:
                    break

        if not task_number:
            logger.warning("[RetrievalAgent] No ServiceNow task number detected in user message")
            state["snow_status"] = "missing_task_id"
            state["snow_raw_data"] = json.dumps({
                "status": "error",
                "error_message": "No ServiceNow task number found in message.",
            })
            yield self._message(ctx, "No ServiceNow task number detected. Please provide an SCTASK number.")
            return

        state["task_number"] = task_number
        logger.info("[RetrievalAgent] Identified task number: %s. Initiating deterministic REST fetch...", task_number)

        # 2. Call ServiceNow API deterministically
        result = await asyncio.to_thread(get_servicenow_task, task_number)

        status = result.get("status", "error")
        state["snow_status"] = status
        state["snow_raw_data"] = json.dumps(result, indent=2, default=str)

        if status == "success":
            task_data = result.get("task", {})
            ritm_data = result.get("requested_item", {})
            logger.info(
                "[RetrievalAgent] Successfully fetched %s (Title: '%s', Priority: %s, RITM: %s, Attachments: %d, Notes: %d)",
                task_number,
                task_data.get("short_description", "N/A"),
                task_data.get("priority", "N/A"),
                ritm_data.get("number", "None") if ritm_data else "None",
                len(result.get("attachments", [])),
                len(result.get("journal", [])),
            )
            status_msg = f"Retrieved ticket {task_number} from ServiceNow successfully."
        else:
            err = result.get("error_message", "Unknown error")
            logger.error("[RetrievalAgent] Failed to retrieve %s from ServiceNow: %s", task_number, err)
            status_msg = f"Failed to retrieve {task_number} from ServiceNow: {err}"

        yield self._message(
            ctx,
            status_msg,
            actions=EventActions(
                state_delta={
                    "task_number": task_number,
                    "snow_status": state["snow_status"],
                    "snow_raw_data": state["snow_raw_data"],
                }
            ),
        )

    def _message(self, ctx: InvocationContext, text: str, actions: EventActions | None = None) -> Event:
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            actions=actions or EventActions(),
        )


retrieval_agent = TaskRetrievalAgent(
    name="retrieval_agent",
    description="Deterministically fetches the ticket and attachments from ServiceNow via REST API.",
)
