"""Deterministic final step (no LLM): renders DOCX with active page-cap compaction,
converts to PDF (if LibreOffice is available), saves artifacts, uploads to GCS,
logs structured rendering telemetry, and returns a clean user-facing summary.
"""

import asyncio
from datetime import datetime, timezone
import logging
import os
from typing import AsyncGenerator

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types

from .. import config
from ..tools.fdd_checks import check_fdd, load_draft
from ..tools.fdd_renderer import render_fdd_with_page_cap
from ..tools.observability import log_stage_metrics

logger = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MIME = "application/pdf"
_TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates", "fdd_base.docx")


def _upload_to_gcs(bucket: str, blob_name: str, data: bytes, content_type: str) -> str:
    from google.cloud import storage

    blob = storage.Client().bucket(bucket).blob(blob_name)
    blob.upload_from_string(data, content_type=content_type)
    return f"gs://{bucket}/{blob_name}"


class FddRendererAgent(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        state = ctx.session.state
        task = state.get("task_number") or "UNKNOWN"
        logger.info("[RendererAgent] Initiating final document generation for %s...", task)

        draft_raw = state.get("fdd_draft") or state.get("fdd_draft_json")
        try:
            fdd = load_draft(draft_raw)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[RendererAgent] Cannot render FDD: invalid or missing draft in state (%s). Available state keys: %s",
                exc,
                list(state.keys()),
            )
            yield self._message(ctx, f"FDD could not be rendered: invalid draft ({exc}).")
            return

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        docx_filename = f"FDD_{task}_{stamp}.docx"
        pdf_filename = f"FDD_{task}_{stamp}.pdf"

        template = _TEMPLATE if os.path.exists(_TEMPLATE) else None
        logger.info("[RendererAgent] Using base template: %s", template or "Standard default layout")

        render_out = await asyncio.to_thread(
            render_fdd_with_page_cap,
            fdd,
            template,
            convert_pdf=True,
        )
        docx_bytes = render_out.docx_bytes
        pdf_bytes = render_out.pdf_bytes
        pages = render_out.actual_pdf_pages

        artifact_delta = {}
        if ctx.artifact_service:
            v_docx = await ctx.artifact_service.save_artifact(
                app_name=ctx.app_name,
                user_id=ctx.user_id,
                session_id=ctx.session.id,
                filename=docx_filename,
                artifact=types.Part.from_bytes(data=docx_bytes, mime_type=DOCX_MIME),
            )
            artifact_delta[docx_filename] = v_docx

            if pdf_bytes:
                v_pdf = await ctx.artifact_service.save_artifact(
                    app_name=ctx.app_name,
                    user_id=ctx.user_id,
                    session_id=ctx.session.id,
                    filename=pdf_filename,
                    artifact=types.Part.from_bytes(data=pdf_bytes, mime_type=PDF_MIME),
                )
                artifact_delta[pdf_filename] = v_pdf

        # Optional GCS Upload for DOCX and PDF (uses FDD_OUTPUT_BUCKET or KNOWLEDGE_GCS_BUCKET)
        target_bucket = config.FDD_OUTPUT_BUCKET or config.KNOWLEDGE_GCS_BUCKET
        docx_gcs_uri = None
        pdf_gcs_uri = None
        docx_download_url = None
        pdf_download_url = None

        if target_bucket:
            try:
                docx_blob = f"fdd/{task}/{docx_filename}"
                docx_gcs_uri = await asyncio.to_thread(
                    _upload_to_gcs, target_bucket, docx_blob, docx_bytes, DOCX_MIME
                )
                docx_download_url = f"https://storage.cloud.google.com/{target_bucket}/{docx_blob}"
                if pdf_bytes:
                    pdf_blob = f"fdd/{task}/{pdf_filename}"
                    pdf_gcs_uri = await asyncio.to_thread(
                        _upload_to_gcs, target_bucket, pdf_blob, pdf_bytes, PDF_MIME
                    )
                    pdf_download_url = f"https://storage.cloud.google.com/{target_bucket}/{pdf_blob}"
            except Exception as exc:  # noqa: BLE001
                logger.exception("[RendererAgent] GCS upload to bucket '%s' failed: %s", target_bucket, exc)

        remaining_issues = check_fdd(fdd, state.get("task_number"))
        review_status = state.get("review_status") or "max_iterations_reached"

        log_stage_metrics(
            logger,
            "Rendering",
            {
                "task_number": task,
                "review_status": review_status,
                "review_readiness": state.get("review_readiness") or "UNKNOWN",
                "remaining_check_issues": len(remaining_issues),
                "final_word_count": render_out.word_count,
                "word_limit": config.FDD_MAX_WORDS,
                "within_word_limit": render_out.within_word_limit,
                "measured_docx_pages": render_out.measured_docx_pages,
                "actual_pdf_pages": render_out.actual_pdf_pages,
                "effective_pages": render_out.effective_pages,
                "page_validation_method": render_out.page_validation_method,
                "target_pages": config.FDD_MAX_PAGES,
                "hard_max_pages": config.FDD_HARD_MAX_PAGES,
                "within_target_pages": render_out.within_target_pages,
                "within_hard_cap": render_out.within_hard_cap,
                "compaction_level": render_out.compaction_level,
                "reduction_level": render_out.reduction_level,
                "redundancies_removed_count": len(render_out.redundancies_removed),
                "docx_bytes": len(docx_bytes),
                "pdf_bytes": len(pdf_bytes) if pdf_bytes else 0,
                "rendering_warnings": render_out.warnings,
            },
        )

        result = {
            "task_number": task,
            "status": "ready",
            "docx_file": docx_filename,
            "docx_download_url": docx_download_url or docx_gcs_uri,
            "pdf_file": pdf_filename if pdf_bytes else None,
            "pdf_download_url": pdf_download_url or pdf_gcs_uri,
            "pages": pages,
            "measured_docx_pages": render_out.measured_docx_pages,
            "effective_pages": render_out.effective_pages,
            "page_validation_method": render_out.page_validation_method,
            "word_count": render_out.word_count,
            "compaction_level": render_out.compaction_level,
            "reduction_level": render_out.reduction_level,
            "within_hard_cap": render_out.within_hard_cap,
        }

        # Clean user-facing message with direct download links
        msg_parts = [
            "### Your Functional Design Document (FDD) is Ready!\n",
            f"The FDD for **{task}** has been generated and validated.\n",
            "**Download or Access Your Document:**",
        ]

        if docx_download_url:
            msg_parts.append(f"- **Word Document (DOCX)**: [{docx_filename}]({docx_download_url})")
        else:
            msg_parts.append(f"- **Word Document (DOCX)**: `{docx_filename}` (available in Artifacts tab)")

        if pdf_bytes:
            page_info = f" ({pages} pages)" if pages else ""
            if pdf_download_url:
                msg_parts.append(f"- **PDF Document**: [{pdf_filename}]({pdf_download_url}){page_info}")
            else:
                msg_parts.append(f"- **PDF Document**: `{pdf_filename}`{page_info} (available in Artifacts tab)")

        if docx_download_url or pdf_download_url:
            msg_parts.append("\n*(Click the link above to open or download directly from Google Cloud Storage)*")

        if fdd.open_questions:
            msg_parts.append(f"\n**Notes for BA Review ({len(fdd.open_questions)}):**")
            msg_parts.extend([f"- {q}" for q in fdd.open_questions])

        # 1. Register artifact and save state delta
        if artifact_delta or result:
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=None,
                actions=EventActions(state_delta={"fdd_result": result}, artifact_delta=artifact_delta),
            )

        # 2. Yield the standalone user-facing chat message (renders as a message card in ADK Web)
        yield self._message(
            ctx,
            "\n".join(msg_parts),
        )

    def _message(self, ctx: InvocationContext, text: str, actions: EventActions | None = None) -> Event:
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            actions=actions or EventActions(),
        )


renderer_agent = FddRendererAgent(
    name="renderer_agent",
    description="Renders the approved FDD JSON into the standard DOCX and PDF formats and stores them.",
)
