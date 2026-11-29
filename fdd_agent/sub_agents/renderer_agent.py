"""Deterministic final step (no LLM): renders DOCX, converts to PDF (if available),
saves artifacts, uploads to GCS, and returns a structured summary.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import AsyncGenerator

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types

from .. import config
from ..tools.fdd_checks import check_fdd, load_draft
from ..tools.fdd_renderer import convert_docx_to_pdf, count_pdf_pages, render_fdd_docx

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

        try:
            fdd = load_draft(state.get("fdd_draft"))
        except Exception as exc:  # noqa: BLE001
            logger.error("[RendererAgent] Cannot render FDD: invalid or missing draft in state (%s)", exc)
            yield self._message(ctx, f"FDD could not be rendered: invalid draft ({exc}).")
            return

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        docx_filename = f"FDD_{task}_{stamp}.docx"
        pdf_filename = f"FDD_{task}_{stamp}.pdf"

        template = _TEMPLATE if os.path.exists(_TEMPLATE) else None
        logger.info("[RendererAgent] Using base template: %s", template or "Standard default layout")
        docx_bytes = render_fdd_docx(fdd, base_template=template)
        logger.info("[RendererAgent] Generated DOCX in-memory (%d bytes)", len(docx_bytes))

        # Attempt high-fidelity PDF conversion via headless LibreOffice
        logger.info("[RendererAgent] Attempting PDF conversion via headless LibreOffice...")
        pdf_bytes = await asyncio.to_thread(convert_docx_to_pdf, docx_bytes)
        if pdf_bytes:
            logger.info("[RendererAgent] PDF conversion successful (%d bytes)", len(pdf_bytes))
        else:
            logger.info("[RendererAgent] PDF conversion skipped (LibreOffice not installed on PATH)")

        artifact_delta = {}
        if ctx.artifact_service:
            # Save DOCX artifact
            v_docx = await ctx.artifact_service.save_artifact(
                app_name=ctx.app_name,
                user_id=ctx.user_id,
                session_id=ctx.session.id,
                filename=docx_filename,
                artifact=types.Part.from_bytes(data=docx_bytes, mime_type=DOCX_MIME),
            )
            artifact_delta[docx_filename] = v_docx
            logger.info("[RendererAgent] Saved DOCX artifact '%s' (version: %s)", docx_filename, v_docx)

            # Save PDF artifact if successfully generated
            if pdf_bytes:
                v_pdf = await ctx.artifact_service.save_artifact(
                    app_name=ctx.app_name,
                    user_id=ctx.user_id,
                    session_id=ctx.session.id,
                    filename=pdf_filename,
                    artifact=types.Part.from_bytes(data=pdf_bytes, mime_type=PDF_MIME),
                )
                artifact_delta[pdf_filename] = v_pdf
                logger.info("[RendererAgent] Saved PDF artifact '%s' (version: %s)", pdf_filename, v_pdf)

        # Optional GCS Upload for DOCX and PDF
        docx_gcs_uri = None
        pdf_gcs_uri = None
        if config.FDD_OUTPUT_BUCKET:
            try:
                docx_gcs_uri = await asyncio.to_thread(
                    _upload_to_gcs, config.FDD_OUTPUT_BUCKET, f"fdd/{task}/{docx_filename}", docx_bytes, DOCX_MIME
                )
                logger.info("[RendererAgent] Uploaded DOCX to GCS: %s", docx_gcs_uri)
                if pdf_bytes:
                    pdf_gcs_uri = await asyncio.to_thread(
                        _upload_to_gcs, config.FDD_OUTPUT_BUCKET, f"fdd/{task}/{pdf_filename}", pdf_bytes, PDF_MIME
                    )
                    logger.info("[RendererAgent] Uploaded PDF to GCS: %s", pdf_gcs_uri)
            except Exception as exc:  # noqa: BLE001
                logger.exception("[RendererAgent] GCS upload to bucket '%s' failed: %s", config.FDD_OUTPUT_BUCKET, exc)

        remaining_issues = check_fdd(fdd, state.get("task_number"))
        review_status = state.get("review_status") or "max_iterations_reached"
        logger.info(
            "[RendererAgent] Completed FDD pipeline for %s. Status: %s. Remaining check issues: %d",
            task,
            review_status,
            len(remaining_issues),
        )

        pages = count_pdf_pages(pdf_bytes) if pdf_bytes else None

        result = {
            "task_number": task,
            "docx_file": docx_filename,
            "pdf_file": pdf_filename if pdf_bytes else None,
            "docx_gcs_uri": docx_gcs_uri,
            "pdf_gcs_uri": pdf_gcs_uri,
            "pages": pages,
            "review_status": review_status,
            "remaining_issues": remaining_issues,
            "open_questions": fdd.open_questions,
        }

        lines = [
            f"Functional Design Document generated for {task}.",
            f"DOCX: {docx_gcs_uri or docx_filename}",
        ]
        if pdf_bytes:
            lines.append(f"PDF:  {pdf_gcs_uri or pdf_filename}" + (f" ({pages} pages)" if pages else ""))
            if pages and pages > config.FDD_HARD_MAX_PAGES:
                lines.append(f"WARNING: {pages} pages exceeds the {config.FDD_MAX_PAGES}-page target; please trim.")
        else:
            lines.append("PDF:  (Install LibreOffice on host/container to enable automatic PDF generation)")

        lines.append(f"Review status: {review_status}")


        if fdd.open_questions:
            lines.append(f"Open questions for the BA ({len(fdd.open_questions)}):")
            lines += [f"- {q}" for q in fdd.open_questions]
        if remaining_issues:
            lines.append(f"Unresolved automated-check issues ({len(remaining_issues)}):")
            lines += [f"- {i}" for i in remaining_issues]

        yield self._message(
            ctx,
            "\n".join(lines),
            actions=EventActions(state_delta={"fdd_result": result}, artifact_delta=artifact_delta),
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
