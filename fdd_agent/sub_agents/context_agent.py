import json
import logging

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext

from .. import config
from ..callbacks import convert_unsupported_attachments
from ..prompts import CONTEXT_INSTRUCTION
from ..tools.knowledge_fabric import get_relevant_knowledge_context, search_knowledge_fabric

logger = logging.getLogger(__name__)

_tools = []
if config.ENABLE_KNOWLEDGE_FABRIC:
    _tools.append(search_knowledge_fabric)

if config.ENABLE_DRIVE_TOOL:
    from ..tools.google_drive import read_google_drive_file

    _tools.append(read_google_drive_file)


def log_context_start(callback_context: CallbackContext):
    task = callback_context.state.get("task_number") or "UNKNOWN"
    logger.info("[ContextAgent] Synthesizing context brief for %s...", task)

    # Automatically pre-fetch relevant Knowledge Fabric standards/reference docs based on ticket content
    if config.ENABLE_KNOWLEDGE_FABRIC and not callback_context.state.get("knowledge_context"):
        raw_data_str = callback_context.state.get("snow_raw_data") or ""
        search_terms = []
        if raw_data_str:
            try:
                raw_json = json.loads(raw_data_str)
                task_data = raw_json.get("task") or {}
                if task_data.get("short_description"):
                    search_terms.append(str(task_data["short_description"]))
                if task_data.get("description"):
                    search_terms.append(str(task_data["description"])[:300])
                for v in raw_json.get("ritm_variables") or []:
                    search_terms.append(f"{v.get('question', '')} {v.get('answer', '')}")
            except Exception:  # noqa: BLE001
                search_terms.append(raw_data_str[:500])

        query = " ".join(search_terms) if search_terms else task
        knowledge_snippet = get_relevant_knowledge_context(query, top_k=config.KNOWLEDGE_MAX_CHUNKS)
        callback_context.state["knowledge_context"] = knowledge_snippet
        logger.info("[ContextAgent] Pre-fetched Knowledge Fabric context (%d chars)", len(knowledge_snippet))
    return None


def log_context_done(callback_context: CallbackContext):
    brief = callback_context.state.get("context", "")
    ready = "CONTEXT_STATUS: READY" in str(brief)
    logger.info(
        "[ContextAgent] Context brief generated (%d chars). Status: %s",
        len(str(brief)),
        "READY" if ready else "INSUFFICIENT",
    )
    return None


context_agent = LlmAgent(
    name="context_agent",
    model=config.FAST_MODEL,
    description="Analyzes the retrieved ServiceNow data, Knowledge Fabric standards, and attachments to produce a structured context brief.",
    instruction=CONTEXT_INSTRUCTION,
    tools=_tools,
    output_key="context",
    before_agent_callback=log_context_start,
    before_model_callback=convert_unsupported_attachments,
    after_agent_callback=log_context_done,
)

