"""Smoke test for ServiceNow connectivity (no LLM involved).

Usage (from ba_agent/):
    python -m scripts.test_servicenow SCTASK0012345
"""

import json
import sys

from fdd_agent.tools.servicenow import get_servicenow_task


class _FakeToolContext:
    def __init__(self):
        self.state = {}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m scripts.test_servicenow <SCTASK number>")
    result = get_servicenow_task(sys.argv[1], _FakeToolContext())
    # Shorten attachment text for readability
    for a in result.get("attachments", []):
        a["text"] = (a.get("text") or "")[:300] + ("..." if len(a.get("text") or "") > 300 else "")
    print(json.dumps(result, indent=2, default=str))
