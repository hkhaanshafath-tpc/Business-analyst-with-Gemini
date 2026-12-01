"""Evidence-first Context Agent: gathers multi-query Knowledge Fabric evidence,
presents a clean non-duplicated ServiceNow pack, and builds a priority-budgeted
Context Brief + Evidence Pack handoff for the Drafter and Reviewer.
"""

import logging

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext

from .. import config
from ..callbacks import convert_unsupported_attachments
from ..prompts import CONTEXT_INSTRUCTION
from ..tools.evidence_builder import build_drafter_handoff, build_servicenow_context_pack
from ..tools.knowledge_fabric import retrieve_knowledge_for_ticket, search_knowledge_fabric
from ..tools.observability import estimate_tokens, log_stage_metrics

logger = logging.getLogger(__name__)

_tools = []
if config.ENABLE_KNOWLEDGE_FABRIC:
    _tools.append(search_knowledge_fabric)

if config.ENABLE_DRIVE_TOOL:
    from ..tools.google_drive import read_google_drive_file

    _tools.append(read_google_drive_file)


def log_context_start(callback_context: CallbackContext):
    task = callback_context.state.get("task_number") or "UNKNOWN"
    logger.info("[ContextAgent] Preparing evidence-first inputs for %s...", task)

    raw_data_str = callback_context.state.get("snow_raw_data") or ""
    retrieval_warnings: list[str] = []

    # 1. Multi-query Knowledge Fabric retrieval from COMPLETE Request Item context
    if config.ENABLE_KNOWLEDGE_FABRIC and not callback_context.state.get("knowledge_context"):
        res = retrieve_knowledge_for_ticket(
            raw_data_str,
            top_k=config.KNOWLEDGE_MAX_CHUNKS,
            max_chars=config.KNOWLEDGE_MAX_CONTEXT_CHARS,
            task_number=task,
        )
        callback_context.state["knowledge_context"] = res.formatted_context
        callback_context.state["knowledge_retrieval_meta"] = {
            "telemetry": res.to_telemetry(),
            "warnings": res.warnings,
            "chunks": [
                rc.chunk.to_metadata(
                    score=rc.score,
                    retrieval_query=rc.retrieval_query,
                    dimension=rc.retrieval_dimension,
                )
                for rc in res.chunks
            ],
        }
        retrieval_warnings = list(res.warnings)
    elif callback_context.state.get("knowledge_retrieval_meta"):
        retrieval_warnings = list((callback_context.state.get("knowledge_retrieval_meta") or {}).get("warnings") or [])

    # 2. Build clean, non-duplicated ServiceNow context pack (ticket + RITM + variables + attachment metadata & chunks)
    snow_pack, all_warnings = build_servicenow_context_pack(
        raw_data_str,
        retrieval_warnings=retrieval_warnings,
    )
    callback_context.state["servicenow_context_pack"] = snow_pack
    callback_context.state["extraction_warnings"] = (
        "\n".join(f"- {w}" for w in all_warnings) if all_warnings else "None."
    )

    kb_text = str(callback_context.state.get("knowledge_context") or "")
    total_input_chars = len(snow_pack) + len(kb_text)
    log_stage_metrics(
        logger,
        "ContextAgentInput",
        {
            "task_number": task,
            "servicenow_evidence_chars": len(snow_pack),
            "knowledge_fabric_evidence_chars": len(kb_text),
            "total_input_chars": total_input_chars,
            "input_token_estimate": estimate_tokens(total_input_chars),
            "warnings_count": len(all_warnings),
        },
    )
    return None


def log_context_done(callback_context: CallbackContext):
    task = callback_context.state.get("task_number") or "UNKNOWN"
    brief = str(callback_context.state.get("context") or "")
    ready = "CONTEXT_STATUS: READY" in brief

    # Build priority-budgeted structured handoff (Context Brief + Evidence Pack + Warnings)
    handoff = build_drafter_handoff(
        context_text=brief,
        snow_raw_data=callback_context.state.get("snow_raw_data"),
        kb_meta=callback_context.state.get("knowledge_retrieval_meta"),
        extraction_warnings=callback_context.state.get("extraction_warnings"),
    )
    callback_context.state["drafter_context_brief"] = handoff["context_brief"]
    callback_context.state["drafter_evidence_pack"] = handoff["evidence_pack"]
    callback_context.state["drafter_warnings"] = handoff["warnings"]
    callback_context.state["drafter_handoff_metrics"] = handoff["metrics"]

    snow_pack_len = len(str(callback_context.state.get("servicenow_context_pack") or ""))
    kb_len = len(str(callback_context.state.get("knowledge_context") or ""))

    log_stage_metrics(
        logger,
        "ContextAgent",
        {
            "task_number": task,
            "status": "READY" if ready else "INSUFFICIENT",
            "input_chars": snow_pack_len + kb_len,
            "input_token_estimate": estimate_tokens(snow_pack_len + kb_len),
            "servicenow_evidence_chars": snow_pack_len,
            "knowledge_fabric_evidence_chars": kb_len,
            "raw_context_output_chars": len(brief),
            "context_brief_chars": handoff["metrics"]["context_brief_chars"],
            "evidence_pack_chars": handoff["metrics"]["evidence_pack_chars"],
            "evidence_items": handoff["metrics"]["evidence_items_supplied"],
            "open_questions": handoff["metrics"]["open_questions_supplied"],
            "warnings_count": handoff["metrics"]["warnings_count"],
        },
    )
    return None


context_agent = LlmAgent(
    name="context_agent",
    model=config.FAST_MODEL,
    description=(
        "Analyzes the retrieved ServiceNow data, prioritized attachments, and multi-query Knowledge Fabric "
        "standards to produce an evidence-first structured context brief and implementation evidence pack."
    ),
    instruction=CONTEXT_INSTRUCTION,
    tools=_tools,
    output_key="context",
    before_agent_callback=log_context_start,
    before_model_callback=convert_unsupported_attachments,
    after_agent_callback=log_context_done,
)
