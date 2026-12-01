"""Structured observability helpers for the BA Agent FDD pipeline.

Logs stage-level metrics (counts, IDs, char/token estimates, statuses, warnings)
without exposing raw source documents or sensitive ticket content.
"""

import json
import logging
from typing import Any


def estimate_tokens(text_or_chars: str | int | None) -> int:
    """Rough token estimate (~4 chars per token for English/technical text)."""
    if text_or_chars is None:
        return 0
    chars = text_or_chars if isinstance(text_or_chars, int) else len(text_or_chars)
    return max(0, (chars + 3) // 4)


def log_stage_metrics(
    logger: logging.Logger,
    stage: str,
    metrics: dict[str, Any],
    level: int = logging.INFO,
) -> None:
    """Emit a single structured JSON-encoded log line for a pipeline stage."""
    payload = {"stage": stage, **metrics}
    try:
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        serialized = str(payload)
    logger.log(level, "[Metrics:%s] %s", stage, serialized)
