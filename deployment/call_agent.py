"""Example of how your agent router calls the deployed BA agent, including attachments.

    python -m deployment.call_agent --resource projects/P/locations/L/reasoningEngines/ID \
        --task SCTASK0012345 --file extra_requirements.pdf
"""

import argparse
import base64
import mimetypes
import os

import vertexai
from vertexai import agent_engines


def build_message(task: str, files: list[str]) -> dict:
    parts = [{"text": f"Generate the Functional Design Document for {task}."}]
    for path in files:
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            parts.append({
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(f.read()).decode(),
                    "display_name": os.path.basename(path),
                }
            })
    return {"role": "user", "parts": parts}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--resource", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--file", action="append", default=[])
    a = p.parse_args()

    _, project, _, location, *_ = a.resource.split("/")
    vertexai.init(project=project, location=location)
    remote = agent_engines.get(a.resource)

    session = remote.create_session(user_id="agent-router")
    final_state_event = None
    for event in remote.stream_query(
        user_id="agent-router", session_id=session["id"], message=build_message(a.task, a.file)
    ):
        author = event.get("author")
        for part in (event.get("content") or {}).get("parts", []):
            if "text" in part and author == "renderer_agent":
                print(part["text"])
        if (event.get("actions") or {}).get("state_delta", {}).get("fdd_result"):
            final_state_event = event["actions"]["state_delta"]["fdd_result"]

    if final_state_event:
        print(f"\nStatus: {final_state_event.get('status', 'ready').upper()}")
        if final_state_event.get("docx_download_url"):
            print(f"DOCX Download: {final_state_event['docx_download_url']}")
        if final_state_event.get("pdf_download_url"):
            print(f"PDF Download:  {final_state_event['pdf_download_url']}")



if __name__ == "__main__":
    main()
