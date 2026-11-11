"""ServiceNow client + ADK tool for retrieving an SC Task with full context.

Auth: OAuth 2.0 password grant (client_id, client_secret, username, password)
against <instance>/oauth_token.do. Falls back to basic auth if SNOW_AUTH_MODE=basic.

ServiceNow prerequisites (ask your ServiceNow admin):
  * An "OAuth API endpoint for external clients" application registry entry
    (this is where client_id / client_secret come from).
  * The integration user needs read access (roles) to: sc_task, sc_req_item,
    sc_item_option_mtom, sys_journal_field, sys_attachment.
"""

import logging
import re
import threading
import time
from typing import Any

import requests

try:
    from google.adk.tools import ToolContext
except ImportError:
    ToolContext = Any  # type: ignore


from .. import config
from .extract import extract_text

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
TASK_NUMBER_RE = re.compile(r"^[A-Z]{2,10}\d{5,}$")


class ServiceNowError(Exception):
    pass


class ServiceNowClient:
    def __init__(self) -> None:
        if not config.SNOW_INSTANCE_URL:
            raise ServiceNowError("SNOW_INSTANCE_URL is not configured")
        self.base = config.SNOW_INSTANCE_URL
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        self._token: str | None = None
        self._token_expiry = 0.0
        self._lock = threading.Lock()

    # ---------------- auth ----------------
    def _get_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._token_expiry - 60:
                return self._token
            logger.info("[ServiceNow] Requesting OAuth access token from %s/oauth_token.do...", self.base)
            resp = requests.post(
                f"{self.base}/oauth_token.do",
                data={
                    "grant_type": "password",
                    "client_id": config.SNOW_CLIENT_ID,
                    "client_secret": config.SNOW_CLIENT_SECRET,
                    "username": config.SNOW_USERNAME,
                    "password": config.SNOW_PASSWORD,
                },
                timeout=config.SNOW_TIMEOUT_SECONDS,
            )
            if resp.status_code != 200:
                raise ServiceNowError(f"OAuth token request failed ({resp.status_code}): {resp.text[:300]}")
            body = resp.json()
            self._token = body["access_token"]
            expires_in = int(body.get("expires_in", 1800))
            self._token_expiry = time.time() + expires_in
            logger.info("[ServiceNow] OAuth access token acquired successfully (valid for %d seconds)", expires_in)
            return self._token

    def _request(self, path: str, params: dict | None = None, raw: bool = False) -> Any:
        url = f"{self.base}{path}"
        kwargs: dict[str, Any] = {"params": params, "timeout": config.SNOW_TIMEOUT_SECONDS}
        if config.SNOW_AUTH_MODE == "basic":
            kwargs["auth"] = (config.SNOW_USERNAME, config.SNOW_PASSWORD)
        elif config.SNOW_AUTH_MODE == "apikey":
            kwargs["headers"] = {"x-sn-apikey": config.SNOW_API_KEY}
        else:
            kwargs["headers"] = {"Authorization": f"Bearer {self._get_token()}"}
        if raw:
            kwargs["headers"] = {**kwargs.get("headers", {}), "Accept": "*/*"}

        resp = self.session.get(url, **kwargs)
        if resp.status_code == 401 and config.SNOW_AUTH_MODE == "oauth":
            self._token = None  # token expired/revoked -> retry once
            kwargs["headers"]["Authorization"] = f"Bearer {self._get_token()}"
            resp = self.session.get(url, **kwargs)
        if resp.status_code >= 400:
            raise ServiceNowError(f"GET {path} failed ({resp.status_code}): {resp.text[:300]}")
        return resp.content if raw else resp.json().get("result")

    def table(self, table: str, query: str, fields: list[str] | None = None, limit: int = 100) -> list[dict]:
        params = {
            "sysparm_query": query,
            "sysparm_display_value": "true",
            "sysparm_exclude_reference_link": "true",
            "sysparm_limit": str(limit),
        }
        if fields:
            params["sysparm_fields"] = ",".join(fields)
        return self._request(f"/api/now/table/{table}", params) or []

    # ---------------- domain calls ----------------
    def get_task(self, number: str) -> dict | None:
        rows = self.table(
            config.SNOW_TASK_TABLE,
            f"number={number}",
            fields=[
                "sys_id", "number", "short_description", "description", "state", "priority",
                "assignment_group", "assigned_to", "opened_by", "opened_at", "due_date",
                "request_item", "request", "cmdb_ci", "business_service", "u_project",
                "close_notes", "sys_created_on", "sys_updated_on",
            ],
            limit=1,
        )
        return rows[0] if rows else None

    def get_requested_item(self, ritm_number: str) -> dict | None:
        rows = self.table(
            "sc_req_item",
            f"number={ritm_number}",
            fields=["sys_id", "number", "short_description", "description", "cat_item",
                    "requested_for", "opened_by", "stage", "request"],
            limit=1,
        )
        return rows[0] if rows else None

    def get_ritm_variables(self, ritm_sys_id: str) -> list[dict]:
        rows = self.table(
            "sc_item_option_mtom",
            f"request_item={ritm_sys_id}",
            fields=["sc_item_option.item_option_new.question_text", "sc_item_option.value"],
            limit=200,
        )
        out = []
        for r in rows:
            q = r.get("sc_item_option.item_option_new.question_text")
            v = r.get("sc_item_option.value")
            if q and v not in (None, ""):
                out.append({"question": q, "answer": v})
        return out

    def get_journal(self, sys_ids: list[str]) -> list[dict]:
        if not sys_ids:
            return []
        rows = self.table(
            "sys_journal_field",
            f"element_idIN{','.join(sys_ids)}^elementINcomments,work_notes^ORDERBYsys_created_on",
            fields=["element", "value", "sys_created_by", "sys_created_on", "name"],
            limit=500,
        )
        return [
            {"type": r.get("element"), "record_table": r.get("name"), "by": r.get("sys_created_by"),
             "at": r.get("sys_created_on"), "text": r.get("value")}
            for r in rows
        ]

    def list_attachments(self, table: str, sys_id: str) -> list[dict]:
        return self._request(
            "/api/now/attachment",
            {"sysparm_query": f"table_name={table}^table_sys_id={sys_id}", "sysparm_limit": "50"},
        ) or []

    def download_attachment(self, attachment_sys_id: str) -> bytes:
        return self._request(f"/api/now/attachment/{attachment_sys_id}/file", raw=True)


_client: ServiceNowClient | None = None


def _get_client() -> ServiceNowClient:
    global _client
    if _client is None:
        _client = ServiceNowClient()
    return _client


def _collect_attachments(client: ServiceNowClient, records: list[tuple[str, str, str]]) -> list[dict]:
    """records: (table, sys_id, record_number)."""
    results, total_chars = [], 0
    for table, sys_id, number in records:
        for meta in client.list_attachments(table, sys_id):
            name = meta.get("file_name", "")
            size = int(meta.get("size_bytes") or 0)
            item = {"file_name": name, "attached_to": number, "content_type": meta.get("content_type"),
                    "size_bytes": size}
            if size > config.ATTACHMENT_MAX_BYTES:
                logger.warning("[ServiceNow] Skipping attachment '%s': exceeds max size (%d > %d bytes)", name, size, config.ATTACHMENT_MAX_BYTES)
                item.update(status="skipped: too large", text="")
            elif total_chars >= config.ATTACHMENT_MAX_TOTAL_CHARS:
                logger.warning("[ServiceNow] Skipping attachment '%s': total text budget reached (%d chars)", name, config.ATTACHMENT_MAX_TOTAL_CHARS)
                item.update(status="skipped: total text budget reached", text="")
            else:
                try:
                    logger.info("[ServiceNow] Downloading attachment '%s' (%d bytes) for %s...", name, size, number)
                    data = client.download_attachment(meta["sys_id"])
                    text, status = extract_text(name, meta.get("content_type", ""), data)
                    logger.info("[ServiceNow] Attachment '%s' text extracted: %d characters (status=%s)", name, len(text), status)
                except ServiceNowError as exc:
                    logger.warning("[ServiceNow] Failed to download attachment '%s': %s", name, exc)
                    text, status = "", f"error: {exc}"
                text = text[: config.ATTACHMENT_MAX_CHARS_PER_FILE]
                total_chars += len(text)
                item.update(status=status, text=text)
            results.append(item)
    return results


def _extract_links(*texts: str) -> list[dict]:
    seen, links = set(), []
    for t in texts:
        for url in URL_RE.findall(t or ""):
            url = url.rstrip(".,;")
            if url in seen:
                continue
            seen.add(url)
            kind = "google_drive" if ("drive.google.com" in url or "docs.google.com" in url) else "other"
            links.append({"url": url, "kind": kind})
    return links


# ============================== ADK TOOL ==============================
def get_servicenow_task(task_number: str, tool_context: ToolContext | None = None) -> dict:
    """Retrieves a ServiceNow SC Task and all related context needed to write a
    Functional Design Document: task fields, the parent Requested Item (RITM)
    and its catalog variables, comments and work notes, the text content of
    attachments on the task and RITM, and any links mentioned in the record.

    Args:
        task_number: The ServiceNow task number, e.g. "SCTASK0012345".

    Returns:
        A dict with keys: status, task, requested_item, ritm_variables,
        journal, attachments, links. On failure: status="error" and error_message.
    """
    number = (task_number or "").strip().upper()
    if not TASK_NUMBER_RE.match(number):
        logger.warning("[ServiceNow] Invalid task number format: '%s'", task_number)
        return {"status": "error", "error_message": f"'{task_number}' does not look like a task number."}
    try:
        logger.info("[ServiceNow] Fetching record %s from table %s...", number, config.SNOW_TASK_TABLE)
        client = _get_client()
        task = client.get_task(number)
        if not task:
            logger.warning("[ServiceNow] No record %s found in table %s", number, config.SNOW_TASK_TABLE)
            return {"status": "error", "error_message": f"No record {number} found in {config.SNOW_TASK_TABLE}."}

        logger.info("[ServiceNow] Task %s found. Checking for parent RITM...", number)
        ritm, variables = None, []
        if task.get("request_item"):
            ritm = client.get_requested_item(task["request_item"])
            if ritm:
                logger.info("[ServiceNow] Found parent RITM: %s. Fetching catalog variables...", ritm.get("number"))
                variables = client.get_ritm_variables(ritm["sys_id"])
                logger.info("[ServiceNow] Retrieved %d catalog variables for %s", len(variables), ritm.get("number"))

        sys_ids = [task["sys_id"]] + ([ritm["sys_id"]] if ritm else [])
        logger.info("[ServiceNow] Fetching journal fields (comments/work notes) for %s...", sys_ids)
        journal = client.get_journal(sys_ids)
        logger.info("[ServiceNow] Retrieved %d journal entries", len(journal))

        records = [(config.SNOW_TASK_TABLE, task["sys_id"], number)]
        if ritm:
            records.append(("sc_req_item", ritm["sys_id"], ritm["number"]))
        attachments = _collect_attachments(client, records)
        logger.info("[ServiceNow] Finished attachment processing. Total collected: %d", len(attachments))
        if tool_context and hasattr(tool_context, "state"):
            tool_context.state["task_number"] = number

        links = _extract_links(
            task.get("description", ""), (ritm or {}).get("description", ""),
            *[j.get("text", "") for j in journal], *[str(v["answer"]) for v in variables],
        )
        return {
            "status": "success",
            "task": task,
            "requested_item": ritm,
            "ritm_variables": variables,
            "journal": journal,
            "attachments": attachments,
            "links": links,
        }
    except ServiceNowError as exc:
        logger.exception("ServiceNow error")
        return {"status": "error", "error_message": str(exc)}
    except requests.RequestException as exc:
        logger.exception("Network error calling ServiceNow")
        return {"status": "error", "error_message": f"Network error: {exc}"}
