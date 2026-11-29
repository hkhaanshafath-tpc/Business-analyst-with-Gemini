"""Test that run_fdd_checks prevents infinite tool call looping."""

import pytest
from unittest.mock import MagicMock
from fdd_agent.tools.fdd_checks import run_fdd_checks
from tests.test_fdd_offline import SAMPLE


def test_run_fdd_checks_escalates_on_0_issues():
    tool_context = MagicMock()
    tool_context.state = {"fdd_draft": SAMPLE, "task_number": "SCTASK0012345"}
    tool_context.actions = MagicMock()

    res = run_fdd_checks(tool_context)
    assert res["passed"] is True
    assert tool_context.state["review_status"] == "approved"
    assert tool_context.actions.escalate is True


def test_run_fdd_checks_halts_repeated_tool_calls():
    tool_context = MagicMock()
    tool_context.state = {"fdd_draft": SAMPLE, "task_number": "SCTASK0012345", "_fdd_checks_call_count": 1}
    tool_context.actions = MagicMock()

    res = run_fdd_checks(tool_context)
    assert res["passed"] is True
    assert tool_context.actions.escalate is True
    assert "Do not call" in res["instruction"] or "already executed" in res["instruction"]
