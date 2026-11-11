"""Diagnose ServiceNow access step by step (auth -> each table -> a specific task).

Usage (from ba_agent/):
    python -m scripts.diagnose_servicenow SCTASK0012345

Share the output (it masks secrets) with your ServiceNow admin.
Key fact: ServiceNow usually returns HTTP 200 with an EMPTY list (not 403) when
the user lacks read ACLs - so "no data" almost always means missing roles/ACLs.
"""

import sys

from fdd_agent import config
from fdd_agent.tools.servicenow import ServiceNowClient, ServiceNowError

TABLES = [config.SNOW_TASK_TABLE, "sc_req_item", "sc_item_option_mtom", "sys_journal_field", "sys_attachment"]


def mask(v: str) -> str:
    return "(empty)" if not v else (v[:3] + "***" + v[-2:] if len(v) > 6 else "***")


def main(task_number: str | None) -> None:
    print("== Configuration ==")
    print("Instance :", config.SNOW_INSTANCE_URL or "(empty)")
    print("Auth mode:", config.SNOW_AUTH_MODE)
    print("Client ID:", mask(config.SNOW_CLIENT_ID), "| Secret:", mask(config.SNOW_CLIENT_SECRET))
    print("Username :", config.SNOW_USERNAME or "(empty)", "| Password:", mask(config.SNOW_PASSWORD))

    client = ServiceNowClient()

    print("\n== Step 1: authentication ==")
    if config.SNOW_AUTH_MODE == "oauth":
        try:
            client._get_token()
            print("OK - OAuth token obtained.")
        except ServiceNowError as exc:
            print("FAILED -", exc)
            print("Ask admin: is the OAuth client active, password grant allowed, user not locked,"
                  " and is the user allowed to use OAuth?")
            return
    else:
        print(f"Using {config.SNOW_AUTH_MODE} auth (checked in step 2).")

    print("\n== Step 2: read access per table (any 1 record) ==")
    for table in TABLES:
        try:
            rows = client.table(table, "", fields=["sys_id"], limit=1)
            print(f"{table:22s} {'OK - can read' if rows else 'EMPTY - no read access (ACL/role) or table empty'}")
        except ServiceNowError as exc:
            print(f"{table:22s} ERROR - {exc}")

    if task_number:
        print(f"\n== Step 3: lookup {task_number} ==")
        try:
            task = client.get_task(task_number.upper())
            if task:
                print("OK - found:", task.get("number"), "-", task.get("short_description"))
                print("Fields returned:", ", ".join(sorted(task.keys())))
            else:
                print("NOT FOUND - either the number is wrong, or this user cannot see it "
                      "(e.g. ACLs restrict sc_task to assignment-group members).")
        except ServiceNowError as exc:
            print("ERROR -", exc)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
