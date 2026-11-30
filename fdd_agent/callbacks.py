"""ADK callbacks: state initialisation, pipeline gating, attachment handling."""

import json
import logging
from datetime import date

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest
from google.genai import types

from . import config
from .tools.extract import extract_text

logger = logging.getLogger(__name__)

# MIME types Gemini can read natively when sent as inline_data.
GEMINI_NATIVE_MIME_PREFIXES = ("application/pdf", "image/", "text/plain", "audio/", "video/")


def init_state(callback_context: CallbackContext):
    """Before the root agent: seed values used by instruction templates."""
    logger.info("[Pipeline] Starting new BA Agent session run")
    callback_context.state["today"] = date.today().isoformat()
    callback_context.state["classification"] = config.DOCUMENT_CLASSIFICATION
    # Reset per-run values so a second request in the same session starts clean.
    for key in (
        "context", "fdd_draft", "fdd_draft_json", "review_feedback", "review_status",
        "task_number", "snow_raw_data", "snow_status", "knowledge_context",
        "validation_report", "validation_issue_count", "review_iteration", "fdd_result",
        "_fdd_checks_call_count",
    ):
        callback_context.state[key] = None
    callback_context.state["validation_report"] = "Not yet run."
    callback_context.state["review_feedback"] = ""

    logger.debug("[Pipeline] Session state initialized and cleared for new execution")
    return None


def gate_on_context(callback_context: CallbackContext):
    """Before the drafting pipeline: stop early if research could not find enough."""
    context = str(callback_context.state.get("context", ""))
    is_ready = "CONTEXT_STATUS: READY" in context
    if is_ready:
        logger.info("[PipelineGate] Context verified as READY. Proceeding to FDD drafting pipeline.")
        return None

    reason = context.strip().splitlines()[-1] if context.strip() else "No context gathered."
    logger.warning("[PipelineGate] Context INSUFFICIENT (%s). Halting drafting pipeline.", reason)
    return types.Content(
        role="model",
        parts=[types.Part(text=f"FDD not generated. {reason}\n"
                               "Provide a valid ServiceNow task number (e.g. SCTASK0012345) "
                               "or attach the source documents.")],
    )


def store_draft_json(callback_context: CallbackContext):
    """After drafter/refiner: keep a pretty JSON copy for the next prompt."""
    draft = callback_context.state.get("fdd_draft")
    if draft is not None:
        if isinstance(draft, str):
            callback_context.state["fdd_draft_json"] = draft
        elif hasattr(draft, "model_dump_json"):
            callback_context.state["fdd_draft_json"] = draft.model_dump_json(indent=1)
        elif hasattr(draft, "model_dump"):
            callback_context.state["fdd_draft_json"] = json.dumps(
                draft.model_dump(), indent=1, ensure_ascii=False
            )
        elif isinstance(draft, dict):
            callback_context.state["fdd_draft_json"] = json.dumps(
                draft, indent=1, ensure_ascii=False, default=str
            )
        else:
            try:
                callback_context.state["fdd_draft_json"] = json.dumps(
                    draft, indent=1, ensure_ascii=False, default=str
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[store_draft_json] Failed to dump draft to json: %s", exc)
                callback_context.state["fdd_draft_json"] = str(draft)
        logger.info("[StateUpdate] Updated and cached fdd_draft_json in session state")
    return None



def convert_unsupported_attachments(callback_context: CallbackContext, llm_request: LlmRequest):
    """Before the context agent calls Gemini: files the API caller attached that
    Gemini cannot read natively (DOCX, XLSX, ...) are converted to text parts.
    PDFs and images are passed through untouched."""
    converted_count = 0
    for content in llm_request.contents or []:
        new_parts = []
        for part in content.parts or []:
            blob = part.inline_data
            if blob and blob.mime_type and not blob.mime_type.startswith(GEMINI_NATIVE_MIME_PREFIXES):
                name = getattr(blob, "display_name", None) or "attachment"
                text, status = extract_text(name, blob.mime_type, blob.data or b"")
                text = text[: config.ATTACHMENT_MAX_CHARS_PER_FILE]
                logger.info(
                    "[AttachmentHandler] Converted caller attachment '%s' (%s) -> extracted text (%d chars, status: %s)",
                    name, blob.mime_type, len(text), status
                )
                new_parts.append(types.Part(
                    text=f"[User attachment: {name} ({blob.mime_type}) - {status}]\n{text}"
                ))
                converted_count += 1
            else:
                new_parts.append(part)
        content.parts = new_parts

    if converted_count > 0:
        logger.info("[AttachmentHandler] Total non-native attachments preprocessed: %d", converted_count)
    return None
